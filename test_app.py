# -*- coding: utf-8 -*-
"""
Тести для WikiRank (app.py).
Запуск:  pytest test_app.py -v
Покриття: формула, авторизація, ролі, конкурси, користувачі,
оцінки, коментарі, результати, CSV-експорт, i18n.
"""
import json
import os
import tempfile

import pytest

# окрема тимчасова БД для кожного запуску тестів
_db_fd, _db_path = tempfile.mkstemp(suffix=".db")
os.close(_db_fd)
os.environ["WIKIRANK_DB"] = _db_path
os.environ["SECRET_KEY"] = "test-secret"

import app as wr  # noqa: E402  (імпорт після налаштування середовища)


@pytest.fixture()
def client():
    wr.app.config["TESTING"] = True
    with wr.app.test_client() as c:
        yield c


@pytest.fixture()
def admin(client):
    """Клієнт, залогінений як адмін за замовчуванням (admin/admin)."""
    client.post("/login", data={"login": "admin", "password": "admin"})
    return client


def make_jury(admin_client, login="jury1", password="jurypass", name="Журі Один"):
    admin_client.post("/admin/user/save", data={
        "login": login, "password": password, "name": name, "role": "jury"})


def add_jury_to_contest(admin_client, contest, *logins):
    """Журі бачить і оцінює лише конкурси, до яких його додано (contest_jury)."""
    admin_client.post("/admin/contest/save", data={
        "id": contest["id"], "name": contest["name"], "template": contest["template"],
        "projects": "\n".join(contest["projects"]), "participants": "\n".join(contest["participants"]),
        "formula": contest["formula"], "start": contest["start"], "end": contest["end"],
        "jury": list(logins)})


def login_as(client, login, password):
    client.get("/logout")
    return client.post("/login", data={"login": login, "password": password})


def make_contest(admin_client, name="Тестовий конкурс",
                 formula="bytes / 1000 + quality * 10"):
    admin_client.post("/admin/contest/save", data={
        "id": "",
        "name": name,
        "projects": "https://uk.wikivoyage.org/wiki/Головна_сторінка\n"
                    "https://uk.wikiquote.org/wiki/Головна_сторінка",
        "participants": "Учасник1\nУчасник2\nUserThree",
        "formula": formula,
        "template": "https://uk.wikivoyage.org/wiki/Шаблон:Test_2026",
        "start": "2026-01-01",
        "end": "2026-12-31",
    })
    return wr_get_contests()[-1]


def wr_get_contests():
    with wr.app.app_context():
        return wr.get_contests()


# ─────────────────────────────────────────────────────────────
# 1. Формула ранжування
# ─────────────────────────────────────────────────────────────
class TestFormula:
    def test_simple_arithmetic(self):
        assert wr.eval_formula("2 + 2 * 2", {}) == 6

    def test_variables(self):
        v = {"bytes": 5000, "edits": 10, "articles": 4, "quality": 7.5}
        assert wr.eval_formula("bytes / 1000 + quality * 10", v) == 80.0

    def test_all_variables_available(self):
        v = {"bytes": 1, "edits": 2, "articles": 3, "quality": 4}
        assert wr.eval_formula("bytes + edits + articles + quality", v) == 10

    def test_parentheses_and_unary(self):
        v = {"bytes": 100, "quality": 2}
        assert wr.eval_formula("-(bytes) * (quality + 1)", v) == -300

    def test_power(self):
        assert wr.eval_formula("quality ** 2", {"quality": 3}) == 9

    def test_unknown_variable_rejected(self):
        assert wr.eval_formula("hacker_var + 1", {}) is None

    def test_code_injection_rejected(self):
        # спроби виконати довільний код мають повертати None
        assert wr.eval_formula("__import__('os').system('id')", {}) is None
        assert wr.eval_formula("().__class__", {}) is None
        assert wr.eval_formula("open('/etc/passwd')", {}) is None

    def test_syntax_error_rejected(self):
        assert wr.eval_formula("bytes +* 2", {"bytes": 1}) is None
        assert wr.eval_formula("", {}) is None

    def test_validate_formula(self):
        assert wr.validate_formula("bytes / 1000 + quality * 10")
        assert not wr.validate_formula("")
        assert not wr.validate_formula("import os")
        assert not wr.validate_formula("evil()")


# ─────────────────────────────────────────────────────────────
# 2. Авторизація та доступ
# ─────────────────────────────────────────────────────────────
class TestAuth:
    def test_index_requires_login(self, client):
        r = client.get("/")
        assert r.status_code == 302
        assert "/login" in r.headers["Location"]

    def test_login_wrong_password(self, client):
        r = client.post("/login", data={"login": "admin", "password": "wrong"})
        assert r.status_code == 200  # залишаємось на сторінці входу

    def test_login_ok_and_logout(self, client):
        r = client.post("/login", data={"login": "admin", "password": "admin"})
        assert r.status_code == 302
        assert client.get("/").status_code == 200
        client.get("/logout")
        assert client.get("/").status_code == 302

    def test_default_admin_created(self):
        with wr.app.app_context():
            row = wr.db().execute(
                "SELECT * FROM users WHERE login='admin'").fetchone()
        assert row is not None
        assert row["role"] == "admin"

    def test_password_is_hashed(self):
        with wr.app.app_context():
            row = wr.db().execute(
                "SELECT pass FROM users WHERE login='admin'").fetchone()
        assert row["pass"] != "admin"
        assert row["pass"].startswith(("pbkdf2:", "scrypt:"))

    def test_jury_cannot_open_admin_routes(self, admin):
        make_jury(admin, "juryX", "pw1234")
        login_as(admin, "juryX", "pw1234")
        r = admin.post("/admin/contest/save", data={"name": "x"})
        assert r.status_code == 403
        r = admin.post("/admin/user/save", data={"login": "h", "password": "h"})
        assert r.status_code == 403

    def test_api_requires_login(self, client):
        client.get("/logout")
        r = client.post("/api/score", json={"contest": "c1",
                                            "participant": "U", "value": 5})
        assert r.status_code == 302


# ─────────────────────────────────────────────────────────────
# 3. Керування користувачами
# ─────────────────────────────────────────────────────────────
class TestUsers:
    def test_admin_creates_jury(self, admin):
        make_jury(admin, "jury_new", "secret1", "Нове Журі")
        with wr.app.app_context():
            row = wr.db().execute(
                "SELECT * FROM users WHERE login='jury_new'").fetchone()
        assert row["name"] == "Нове Журі"
        assert row["role"] == "jury"
        # створене журі може увійти
        r = login_as(admin, "jury_new", "secret1")
        assert r.status_code == 302

    def test_duplicate_login_ignored(self, admin):
        make_jury(admin, "dup", "one11")
        make_jury(admin, "dup", "two22", "Інший")
        with wr.app.app_context():
            rows = wr.db().execute(
                "SELECT * FROM users WHERE login='dup'").fetchall()
        assert len(rows) == 1

    def test_admin_deletes_user_but_not_self(self, admin):
        make_jury(admin, "todelete", "pw1234")
        admin.post("/admin/user/delete", data={"login": "todelete"})
        admin.post("/admin/user/delete", data={"login": "admin"})
        with wr.app.app_context():
            assert wr.db().execute(
                "SELECT * FROM users WHERE login='todelete'").fetchone() is None
            assert wr.db().execute(
                "SELECT * FROM users WHERE login='admin'").fetchone() is not None

    def test_change_password(self, admin):
        make_jury(admin, "chg", "oldpass")
        login_as(admin, "chg", "oldpass")
        admin.post("/password", data={"p1": "newpass", "p2": "newpass"})
        assert login_as(admin, "chg", "newpass").status_code == 302
        # старий пароль більше не діє
        r = login_as(admin, "chg", "oldpass")
        assert r.status_code == 200

    def test_change_password_mismatch_rejected(self, admin):
        make_jury(admin, "mm", "startpw")
        login_as(admin, "mm", "startpw")
        admin.post("/password", data={"p1": "aaaa", "p2": "bbbb"})
        assert login_as(admin, "mm", "startpw").status_code == 302


# ─────────────────────────────────────────────────────────────
# 4. Конкурси
# ─────────────────────────────────────────────────────────────
class TestContests:
    def test_create_contest(self, admin):
        c = make_contest(admin, "Вікімандри-2026")
        assert c["name"] == "Вікімандри-2026"
        assert len(c["projects"]) == 2
        assert c["participants"] == ["Учасник1", "Учасник2", "UserThree"]
        assert c["template"].endswith("Test_2026")

    def test_invalid_formula_replaced_with_default(self, admin):
        c = make_contest(admin, "Зламаний", formula="__import__('os')")
        assert c["formula"] == ""  # некоректну формулу не зберігаємо; порожня = формула не використовується

    def test_edit_contest(self, admin):
        c = make_contest(admin, "До редагування")
        admin.post("/admin/contest/save", data={
            "id": c["id"], "name": "Після редагування",
            "projects": "https://en.wikivoyage.org/wiki/Main_Page",
            "participants": "OnlyOne", "formula": "bytes",
            "template": "", "start": "", "end": ""})
        upd = next(x for x in wr_get_contests() if x["id"] == c["id"])
        assert upd["name"] == "Після редагування"
        assert upd["participants"] == ["OnlyOne"]
        assert upd["formula"] == "bytes"

    def test_delete_contest_cascades(self, admin):
        c = make_contest(admin, "На видалення")
        cid = c["id"]
        admin.post("/api/score", json={"contest": cid,
                                       "participant": "Учасник1", "value": 5})
        admin.post("/api/comment", json={"contest": cid,
                                         "participant": "Учасник1", "text": "тест"})
        admin.post("/admin/contest/delete", data={"id": cid})
        with wr.app.app_context():
            for tbl, col in (("contests", "id"), ("scores", "contest_id"),
                             ("comments", "contest_id"), ("results", "contest_id")):
                rows = wr.db().execute(
                    f"SELECT * FROM {tbl} WHERE {col}=?", (cid,)).fetchall()
                assert rows == [], f"{tbl} не очищено"


# ─────────────────────────────────────────────────────────────
# 5. Оцінки, коментарі, результати
# ─────────────────────────────────────────────────────────────
class TestAssessment:
    def test_score_save_update_delete(self, admin):
        c = make_contest(admin, "Оцінки")
        cid = c["id"]
        admin.post("/api/score", json={"contest": cid, "participant": "Учасник1",
                                       "article": "Стаття А", "value": 7})
        admin.post("/api/score", json={"contest": cid, "participant": "Учасник1",
                                       "article": "Стаття А", "value": 9})
        st = admin.get(f"/api/state/{cid}").get_json()
        assert st["assess"]["Учасник1"]["Стаття А"]["scores"]["admin"] == 9
        # value=null видаляє оцінку
        admin.post("/api/score", json={"contest": cid, "participant": "Учасник1",
                                       "article": "Стаття А", "value": None})
        st = admin.get(f"/api/state/{cid}").get_json()
        assert "admin" not in st["assess"].get("Учасник1", {}).get("Стаття А", {}).get("scores", {})

    def test_scores_independent_per_article(self, admin):
        c = make_contest(admin, "Незалежні статті")
        cid = c["id"]
        admin.post("/api/score", json={"contest": cid, "participant": "Учасник1",
                                       "article": "Стаття А", "value": 5})
        admin.post("/api/score", json={"contest": cid, "participant": "Учасник1",
                                       "article": "Стаття Б", "value": 9})
        st = admin.get(f"/api/state/{cid}").get_json()
        assess = st["assess"]["Учасник1"]
        assert assess["Стаття А"]["scores"]["admin"] == 5
        assert assess["Стаття Б"]["scores"]["admin"] == 9

    def test_average_of_two_juries(self, admin):
        c = make_contest(admin, "Середнє")
        cid = c["id"]
        make_jury(admin, "j_avg", "pw1234", "Друге Журі")
        add_jury_to_contest(admin, c, "j_avg")
        admin.post("/api/score", json={"contest": cid, "participant": "Учасник2",
                                       "article": "Стаття А", "value": 6})
        login_as(admin, "j_avg", "pw1234")
        admin.post("/api/score", json={"contest": cid, "participant": "Учасник2",
                                       "article": "Стаття А", "value": 10})
        st = admin.get(f"/api/state/{cid}").get_json()
        scores = st["assess"]["Учасник2"]["Стаття А"]["scores"]
        assert sorted(scores.values()) == [6, 10]

    def test_quality_is_mean_of_article_means(self, admin):
        # Учасник1: стаття А середня 6 (журі 4 і 8), стаття Б середня 10 (одне журі)
        # якість = (6 + 10) / 2 = 8, а не пласке середнє (4+8+10)/3
        c = make_contest(admin, "Формула якості")
        cid = c["id"]
        make_jury(admin, "j2", "pw1234", "Журі 2")
        add_jury_to_contest(admin, c, "j2")
        admin.post("/api/score", json={"contest": cid, "participant": "Учасник1",
                                       "article": "Стаття А", "value": 4})
        login_as(admin, "j2", "pw1234")
        admin.post("/api/score", json={"contest": cid, "participant": "Учасник1",
                                       "article": "Стаття А", "value": 8})
        admin.post("/api/score", json={"contest": cid, "participant": "Учасник1",
                                       "article": "Стаття Б", "value": 10})
        with wr.app.app_context():
            assess = wr.get_assess(cid)
        quality, n = wr.article_quality(assess["Учасник1"])
        assert quality == 8
        assert n == 3

    def test_comment_saved_with_author_and_date(self, admin):
        c = make_contest(admin, "Коментарі")
        cid = c["id"]
        admin.post("/api/comment", json={
            "contest": cid, "participant": "UserThree", "article": "Стаття А",
            "text": "Гарні описи маршрутів"})
        st = admin.get(f"/api/state/{cid}").get_json()
        cm = st["assess"]["UserThree"]["Стаття А"]["comments"][0]
        assert cm["text"] == "Гарні описи маршрутів"
        assert cm["jury"] == "Admin"
        assert len(cm["date"]) == 16  # YYYY-MM-DD HH:MM

    def test_comments_independent_per_article(self, admin):
        c = make_contest(admin, "Коментарі по статтях")
        cid = c["id"]
        admin.post("/api/comment", json={"contest": cid, "participant": "UserThree",
                                         "article": "Стаття А", "text": "про статтю А"})
        admin.post("/api/comment", json={"contest": cid, "participant": "UserThree",
                                         "article": "Стаття Б", "text": "про статтю Б"})
        st = admin.get(f"/api/state/{cid}").get_json()
        assess = st["assess"]["UserThree"]
        assert assess["Стаття А"]["comments"][0]["text"] == "про статтю А"
        assert assess["Стаття Б"]["comments"][0]["text"] == "про статтю Б"

    def test_comment_length_limited(self, admin):
        c = make_contest(admin, "Довгий")
        admin.post("/api/comment", json={
            "contest": c["id"], "participant": "Учасник1",
            "article": "Стаття А", "text": "x" * 5000})
        st = admin.get(f"/api/state/{c['id']}").get_json()
        assert len(st["assess"]["Учасник1"]["Стаття А"]["comments"][0]["text"]) == 2000

    def test_results_roundtrip(self, admin):
        c = make_contest(admin, "Результати")
        cid = c["id"]
        payload = {"Учасник1": {"perProject": {}, "bytes": 12345,
                                "edits": 10, "articles": 3}}
        admin.post(f"/api/results/{cid}", json=payload)
        with wr.app.app_context():
            row = wr.db().execute(
                "SELECT data FROM results WHERE contest_id=?", (cid,)).fetchone()
        assert json.loads(row["data"]) == payload


# ─────────────────────────────────────────────────────────────
# 6. Експорт CSV
# ─────────────────────────────────────────────────────────────
class TestExport:
    def _prepare(self, admin):
        c = make_contest(admin, "CSV Contest", formula="bytes + quality * 100")
        cid = c["id"]
        admin.post(f"/api/results/{cid}", json={
            "Учасник1": {"perProject": {
                "uk.wikivoyage.org": {"bytes": 800, "edits": 4, "articles": 2},
                "uk.wikiquote.org": {"bytes": 200, "edits": 1, "articles": 1}},
                "bytes": 1000, "edits": 5, "articles": 3},
            "Учасник2": {"perProject": {}, "bytes": 50, "edits": 1, "articles": 1},
        })
        admin.post("/api/score", json={"contest": cid, "participant": "Учасник1",
                                       "article": "Стаття А", "value": 8})
        admin.post("/api/comment", json={"contest": cid, "participant": "Учасник1",
                                         "article": "Стаття А",
                                         "text": "чудова робота"})
        return cid

    def test_quantitative_csv(self, admin):
        cid = self._prepare(admin)
        r = admin.get(f"/export/{cid}.csv?quant=1&qual=0")
        assert r.status_code == 200
        assert "text/csv" in r.content_type
        body = r.get_data(as_text=True)
        assert "Учасник1" in body and "1000" in body
        assert "uk.wikivoyage.org" in body
        # сортування за байтами: Учасник1 вище
        assert body.index("Учасник1") < body.index("Учасник2")

    def test_qualitative_csv_has_score_and_comments(self, admin):
        cid = self._prepare(admin)
        r = admin.get(f"/export/{cid}.csv?quant=1&qual=1")
        body = r.get_data(as_text=True)
        # bytes + quality*100 = 1000 + 800 = 1800
        assert "1800" in body
        assert "чудова робота" in body
        assert "Admin" in body

    def test_csv_requires_login(self, admin):
        cid = self._prepare(admin)
        admin.get("/logout")
        assert admin.get(f"/export/{cid}.csv").status_code == 302

    def test_missing_contest_404(self, admin):
        assert admin.get("/export/nope.csv").status_code == 404

    def test_bom_for_excel(self, admin):
        cid = self._prepare(admin)
        raw = admin.get(f"/export/{cid}.csv").get_data()
        assert raw.startswith("\ufeff".encode("utf-8"))


# ─────────────────────────────────────────────────────────────
# 7. Інтерфейс та i18n
# ─────────────────────────────────────────────────────────────
class TestUI:
    def test_login_page_ukrainian_default(self, client):
        client.get("/logout")
        r = client.get("/login")
        assert "ВікіРанг" in r.get_data(as_text=True)

    def test_login_page_english(self, client):
        client.get("/logout")
        r = client.get("/login?lang=en")
        assert "WikiRank" in r.get_data(as_text=True)

    def test_lang_persists_in_session(self, admin):
        admin.get("/?lang=en")
        r = admin.get("/")
        assert "Assessment" in r.get_data(as_text=True)
        admin.get("/?lang=uk")
        r = admin.get("/")
        assert "Оцінювання" in r.get_data(as_text=True)

    def test_main_page_contains_contest_data(self, admin):
        make_contest(admin, "Видимий конкурс")
        r = admin.get("/")
        body = r.get_data(as_text=True)
        assert "Видимий конкурс" in body

    def test_admin_view_hidden_for_jury(self, admin):
        make_jury(admin, "jury_ui", "pw1234")
        login_as(admin, "jury_ui", "pw1234")
        body = admin.get("/?view=admin").get_data(as_text=True)
        # журі перенаправляється на оцінювання, форм адміна немає
        assert 'action="/admin/contest/save"' not in body


def teardown_module(_):
    try:
        os.unlink(_db_path)
    except OSError:
        pass


# ─────────────────────────────────────────────────────────────
# Мінімум байтів для доповнень + рейтинг статей за балами журі
# ─────────────────────────────────────────────────────────────
class TestMinExpandAndRanking:
    LIST = [
        {"title": "Нова мала", "bytes": 300, "created": True},
        {"title": "Доп велика", "bytes": 5000, "created": False},
        {"title": "Доп мала", "bytes": 200, "created": False},
    ]

    def test_in_scope_drops_small_expansions_only(self):
        small_exp, big_exp, small_new = self.LIST[2], self.LIST[1], self.LIST[0]
        assert wr.in_scope(small_exp, "all", (), 0)
        assert not wr.in_scope(small_exp, "all", (), 500)
        assert wr.in_scope(big_exp, "all", (), 500)
        assert wr.in_scope(small_new, "all", (), 500)        # нові не відсіюються
        assert not wr.in_scope(small_exp, "expanded", (), 500)

    def test_scope_titles_with_threshold(self):
        r = {"perProject": {"h": {"list": self.LIST}}}
        assert wr.scope_titles(r, "all", (), 0) is None
        assert wr.scope_titles(r, "all", (), 500) == {"Нова мала", "Доп велика"}

    def test_parse_min_expand(self):
        assert wr.parse_min_expand("1500") == 1500
        assert wr.parse_min_expand("-5") == 0
        assert wr.parse_min_expand("abc") == 0
        assert wr.parse_min_expand("") == 0

    def test_kind_quality_separates_created_and_expanded(self):
        r = {"perProject": {"h": {"list": self.LIST}}}
        a = {"Нова мала": {"scores": {"j1": 8, "j2": 6}},
             "Доп велика": {"scores": {"j1": 4}},
             "Доп мала": {"scores": {"j1": 10}}}
        kq = wr.kind_quality(a, r, "all", (), 0)
        assert kq["created"] == (7.0, 1)
        assert kq["expanded"] == (7.0, 2)               # (4 + 10) / 2
        kq = wr.kind_quality(a, r, "all", (), 500)           # «Доп мала» відсіяна
        assert kq["expanded"] == (4.0, 1)

    def test_save_min_expand_and_distribute_skips_small(self, admin):
        make_jury(admin, "jx", "jurypass", "Журі Х")
        admin.post("/admin/contest/save", data={
            "id": "cme", "name": "Мін доповнення", "participants": "U1",
            "projects": "https://uk.wikivoyage.org/wiki/X", "jury": ["jx"],
            "min_expand": "500", "review_scope": "all"})
        with wr.app.app_context():
            row = wr.db().execute("SELECT min_expand FROM contests WHERE id='cme'").fetchone()
            assert row["min_expand"] == 500
        admin.post("/api/results/cme", json={"U1": {
            "bytes": 5500, "edits": 3, "articles": 3,
            "perProject": {"uk.wikivoyage.org": {"bytes": 5500, "list": self.LIST}}}})
        resp = admin.post("/api/distribute/cme", json={"per_article": 1})
        assert resp.get_json()["items"] == 2
        with wr.app.app_context():
            arts = {r["article"] for r in wr.db().execute(
                "SELECT article FROM article_assignments WHERE contest_id='cme'")}
        assert arts == {"Нова мала", "Доп велика"}

    def test_export_has_split_score_columns_and_sort(self, admin):
        admin.post("/admin/contest/save", data={
            "id": "cex", "name": "Експорт", "participants": "A\nB",
            "projects": "https://uk.wikivoyage.org/wiki/X"})
        mk = lambda b: {"bytes": b, "edits": 1, "articles": 2, "perProject": {"uk.wikivoyage.org": {
            "bytes": b, "list": [{"title": f"n{b}", "bytes": b, "created": True},
                                 {"title": f"e{b}", "bytes": b, "created": False}]}}}
        admin.post("/api/results/cex", json={"A": mk(2000), "B": mk(3000)})
        with wr.app.app_context():
            con = wr.db()
            for p, art, v in (("A", "n2000", 9), ("A", "e2000", 3), ("B", "n3000", 2), ("B", "e3000", 8)):
                con.execute("INSERT INTO article_scores VALUES('cex',?,?,?,?)", (p, art, "j", v))
            con.commit()
        body = admin.get("/export/cex.csv?quant=1&qual=1&sort=qc").data.decode("utf-8-sig")
        lines = body.strip().splitlines()
        assert "Бал: нові" in lines[0] and "Бал: доповнені" in lines[0]
        assert lines[1].split(",")[1] == "A"             # A має вищий бал за нові
        body = admin.get("/export/cex.csv?quant=1&qual=1&sort=qe").data.decode("utf-8-sig")
        assert body.strip().splitlines()[1].split(",")[1] == "B"


class TestMinExpandPreview:
    def test_preview_lists_scored_expansions_that_would_drop(self, admin):
        admin.post("/admin/contest/save", data={
            "id": "cpv", "name": "Прев'ю", "participants": "P",
            "projects": "https://uk.wikivoyage.org/wiki/X"})
        lst = [{"title": "Нова", "bytes": 50, "created": True},
               {"title": "Мала доп", "bytes": 200, "created": False},
               {"title": "Велика доп", "bytes": 5000, "created": False},
               {"title": "Мала без оцінки", "bytes": 100, "created": False}]
        admin.post("/api/results/cpv", json={"P": {"bytes": 5350, "edits": 1, "articles": 4,
                   "perProject": {"h": {"bytes": 5350, "list": lst}}}})
        for a in ("Нова", "Мала доп", "Велика доп"):
            admin.post("/api/score", json={"contest": "cpv", "participant": "P", "article": a, "value": 7})
        d = admin.get("/api/min_expand_preview/cpv?value=1000").get_json()
        assert d["count"] == 1 and d["items"][0]["article"] == "Мала доп"   # нова й без оцінки не рахуються
        assert admin.get("/api/min_expand_preview/cpv?value=0").get_json()["count"] == 0

    def test_preview_admin_only(self, admin):
        make_jury(admin, "jp", "jurypass", "Журі П")
        login_as(admin, "jp", "jurypass")
        assert admin.get("/api/min_expand_preview/cpv?value=10").status_code == 403


class TestMinCreated:
    def test_in_scope_min_new(self):
        new_small = {"title": "n", "bytes": 3000, "created": True}
        new_big = {"title": "N", "bytes": 4000, "created": True}
        exp_small = {"title": "e", "bytes": 3000, "created": False}
        assert not wr.in_scope(new_small, "all", (), 0, 3500)
        assert wr.in_scope(new_big, "all", (), 0, 3500)
        assert wr.in_scope(exp_small, "all", (), 0, 3500)          # поріг нових не діє на доповнення
        assert not wr.in_scope(exp_small, "all", (), 3500, 0)
        assert wr.scope_titles({"perProject": {"h": {"list": [new_small, new_big]}}}, "all", (), 0, 3500) == {"N"}

    def test_save_and_distribute_with_min_created(self, admin):
        make_jury(admin, "jm", "jurypass", "Журі М")
        admin.post("/admin/contest/save", data={
            "id": "cmc", "name": "Мін нова", "participants": "U", "jury": ["jm"],
            "projects": "https://uk.wikivoyage.org/wiki/X", "min_created": "3500", "min_expand": "3500"})
        lst = [{"title": "Нова мала", "bytes": 3000, "created": True},
               {"title": "Нова ок", "bytes": 4000, "created": True},
               {"title": "Доп мала", "bytes": 3000, "created": False},
               {"title": "Доп ок", "bytes": 3600, "created": False}]
        admin.post("/api/results/cmc", json={"U": {"bytes": 13600, "edits": 4, "articles": 4,
                   "perProject": {"h": {"bytes": 13600, "list": lst}}}})
        assert admin.post("/api/distribute/cmc", json={}).get_json()["items"] == 2
        admin.post("/api/score", json={"contest": "cmc", "participant": "U", "article": "Нова ок", "value": 5})
        d = admin.get("/api/min_expand_preview/cmc?value=3500&value_new=4500").get_json()
        assert d["count"] == 1 and d["items"][0]["article"] == "Нова ок"   # 4000 < 4500
        assert admin.get("/api/min_expand_preview/cmc?value=3500&value_new=3500").get_json()["count"] == 0
        d = admin.get("/api/min_expand_preview/cmc?value=3500&value_new=3500&value_bytes=99999").get_json()
        assert d["count"] == 1    # поріг внеску учасника теж відсіює


class TestMinBytesConfigurable:
    def test_default_is_off_and_configurable(self, admin):
        make_jury(admin, "jb", "jurypass", "Журі Б")
        for cid, mb in (("cb0", ""), ("cb1", "5000")):
            admin.post("/admin/contest/save", data={
                "id": cid, "name": cid, "participants": "S", "jury": ["jb"],
                "projects": "https://uk.wikivoyage.org/wiki/X", "min_bytes": mb})
            admin.post(f"/api/results/{cid}", json={"S": {"bytes": 2000, "edits": 1, "articles": 1,
                       "perProject": {"h": {"bytes": 2000, "list": [{"title": "T", "bytes": 2000, "created": True}]}}}})
        assert admin.post("/api/distribute/cb0", json={}).get_json().get("items") == 1   # без порога
        assert admin.post("/api/distribute/cb1", json={}).status_code == 400            # 2000 < 5000


class TestExcludedArticles:
    """Позначка «не зараховується»: оцінки ігноруються в підсумках, але не видаляються."""

    def _setup(self, admin):
        c = make_contest(admin)
        admin.post("/api/score", json={"contest": c["id"], "participant": "Учасник1",
                                       "article": "Стаття А", "value": 4})
        return c

    def test_exclude_requires_reason(self, admin):
        c = self._setup(admin)
        r = admin.post("/api/exclude", json={"contest": c["id"], "participant": "Учасник1",
                                             "article": "Стаття А", "excluded": True, "reason": "  "})
        assert r.status_code == 400

    def test_excluded_scores_not_counted_but_kept(self, admin):
        c = self._setup(admin)
        admin.post("/api/exclude", json={"contest": c["id"], "participant": "Учасник1",
                                         "article": "Стаття А", "excluded": True,
                                         "reason": "Переклад без доповнення"})
        with wr.app.app_context():
            a = wr.get_assess(c["id"])["Учасник1"]["Стаття А"]
            assert a["excluded"]["reason"] == "Переклад без доповнення"
            assert a["scores"] == {}                       # не враховується
            assert list(a["raw_scores"].values()) == [4]   # але збережено
            q, n = wr.article_quality(wr.get_assess(c["id"])["Учасник1"])
            assert n == 0

    def test_undo_restores_scores(self, admin):
        c = self._setup(admin)
        base = {"contest": c["id"], "participant": "Учасник1", "article": "Стаття А"}
        admin.post("/api/exclude", json={**base, "excluded": True, "reason": "x"})
        admin.post("/api/exclude", json={**base, "excluded": False})
        with wr.app.app_context():
            a = wr.get_assess(c["id"])["Учасник1"]["Стаття А"]
            assert a["excluded"] is None and list(a["scores"].values()) == [4]

    def test_jury_without_access_forbidden(self, admin):
        c = self._setup(admin)
        make_jury(admin)
        login_as(admin, "jury1", "jurypass")
        r = admin.post("/api/exclude", json={"contest": c["id"], "participant": "Учасник1",
                                             "article": "Стаття А", "excluded": True, "reason": "x"})
        assert r.status_code == 403


class TestScoresExport:
    def test_all_scores_csv(self, admin):
        c = make_contest(admin)
        make_jury(admin)
        add_jury_to_contest(admin, c, "jury1")
        admin.post("/api/score", json={"contest": c["id"], "participant": "Учасник1",
                                       "article": "Стаття А", "value": 4})
        admin.post("/api/review", json={"contest": c["id"], "participant": "Учасник2",
                                        "article": "Стаття Б", "reviewed": True})
        admin.post("/api/exclude", json={"contest": c["id"], "participant": "Учасник1",
                                         "article": "Стаття А", "excluded": True, "reason": "Переклад"})
        r = admin.get(f"/export/{c['id']}/scores.csv")
        assert r.status_code == 200
        text = r.data.decode("utf-8-sig")
        lines = text.strip().splitlines()
        assert len(lines) == 3                       # заголовок + 2 рядки
        assert "Стаття А" in text and "Переклад" in text and ",4.0," in text
        assert "Стаття Б" in text                    # перевірена без оцінки теж є

    def test_scores_csv_admin_only(self, admin):
        c = make_contest(admin)
        make_jury(admin)
        add_jury_to_contest(admin, c, "jury1")
        login_as(admin, "jury1", "jurypass")
        assert admin.get(f"/export/{c['id']}/scores.csv").status_code in (302, 401, 403)


class TestXlsxExport:
    """Кнопка «Таблиця (XLSX)»: вкладки, правила «зараховано», формули, топи й рейтинги."""

    HOST = "uk.wikivoyage.org"

    def _setup(self, admin, **extra):
        c = make_contest(admin)
        make_jury(admin)
        make_jury(admin, "jury2", "jurypass2", "Журі Два")
        data = {
            "id": c["id"], "name": c["name"], "template": c["template"],
            "projects": "https://uk.wikivoyage.org/wiki/Головна_сторінка",
            "participants": "Учасник1\nУчасник2\nUserThree", "formula": c["formula"],
            "start": c["start"], "end": c["end"], "jury": ["jury1", "jury2"],
            "min_created": "3500", "nom_param": "номінація",
            "nominations": "кримськотатарська спадщина\nСтріткод"}
        data.update(extra)
        admin.post("/admin/contest/save", data=data)
        it = lambda title, b, created=True, noms=None: {"title": title, "bytes": b, "created": created,
                                                       **({"noms": noms} if noms else {})}
        admin.post(f"/api/results/{c['id']}", json={
            "Учасник1": {"bytes": 60000, "edits": 5, "articles": 5, "perProject": {self.HOST: {"list": [
                it("Стаття А", 20000), it("Стаття Б", 10000, noms=["кримськотатарська спадщина"]),
                it("Мала", 100), it("Нуль", 8000, False), it("Невичитана", 5000, False)]}}},
            "Учасник2": {"bytes": 30000, "edits": 1, "articles": 1, "perProject": {self.HOST: {"list": [
                it("Стаття В", 30000)]}}},
            "UserThree": {"bytes": 12000, "edits": 1, "articles": 1, "perProject": {self.HOST: {"list": [
                it("Стаття Г", 12000), it("Стріт (Київ)", 9000, noms=["Стріткод"])]}}}})
        def score(login, pw, part, art, val):
            login_as(admin, login, pw)
            admin.post("/api/score", json={"contest": c["id"], "participant": part, "article": art, "value": val})
        score("jury1", "jurypass", "Учасник1", "Стаття А", 5)
        score("jury1", "jurypass", "Учасник1", "Стаття Б", 4)
        score("jury1", "jurypass", "Учасник1", "Нуль", 0)
        score("jury1", "jurypass", "Учасник2", "Стаття В", 3)
        score("jury1", "jurypass", "UserThree", "Стаття Г", 3)
        score("jury2", "jurypass2", "UserThree", "Стаття Г", 4)
        score("jury2", "jurypass2", "UserThree", "Стріт (Київ)", 2)
        login_as(admin, "admin", "admin")
        admin.post("/api/exclude", json={"contest": c["id"], "participant": "Учасник2",
                                         "article": "Стаття В", "excluded": True, "reason": "Переклад"})
        admin.post("/api/comment", json={"contest": c["id"], "participant": "Учасник1",
                                         "article": "Стаття А", "text": "Гарно!"})
        return c

    def _book(self, admin, c, formulas=True):
        openpyxl = pytest.importorskip("openpyxl")
        pytest.importorskip("xlsxwriter")
        r = admin.get(f"/export/{c['id']}/results.xlsx")
        assert r.status_code == 200
        assert r.mimetype == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        import io
        return openpyxl.load_workbook(io.BytesIO(r.data), data_only=not formulas)

    def test_sheets_and_headers(self, admin):
        c = self._setup(admin)
        wb = self._book(admin, c)
        assert wb.sheetnames == ["Усі статті", "Загальна категорія", "Топ 10 створених", "Топ 10 поліпшених",
                                 "Кримськотатарська спадщина", "Стріткод", "Найбільший внесок", "Кількість статей"]
        ws = wb["Усі статті"]
        assert [x.value for x in ws[1]][:7] == ["Стаття", "Учасник", "Тип", "Додано байтів", "Оцінка журі",
                                                 "Конкурсні бали", "Зараховано"]
        assert ws.freeze_panes == "A2"

    def test_counted_rules_and_reasons(self, admin):
        c = self._setup(admin)
        ws = self._book(admin, c)["Усі статті"]
        rows = {r[0].value: r for r in ws.iter_rows(min_row=2)}
        assert len(rows) == 8
        g = lambda t: rows[t][6].value
        reason = lambda t: rows[t][10].value
        assert g("Стаття А") == "Так" and g("Стаття Б") == "Так" and g("Стаття Г") == "Так"
        assert g("Мала") == "Ні" and reason("Мала") == "Менше 3500 байтів"   # нова стаття менша за поріг
        assert g("Нуль") == "Ні" and reason("Нуль") == "Нульова оцінка"
        assert g("Невичитана") == "Ні" and reason("Невичитана") == "Не оцінено"
        assert g("Стаття В") == "Ні" and reason("Стаття В") == "Переклад"    # причина з позначки адміна
        assert rows["Стаття В"][4].value == 3                                # оцінки лишаються видимими
        assert rows["Стаття Г"][4].value == 3.5 and rows["Стаття Г"][8].value == "Журі Два: 4.0; Журі Один: 3.0"   # члени журі за алфавітом
        assert rows["Стаття А"][9].value.endswith("Гарно!")
        assert rows["Стаття А"][2].value == "створено" and rows["Нуль"][2].value == "доповнено"

    def test_points_formula_and_cached_values(self, admin):
        c = self._setup(admin)
        ws = self._book(admin, c)["Усі статті"]
        row = next(r for r in ws.iter_rows(min_row=2) if r[0].value == "Стаття А")
        assert row[5].value == f'=IF(G{row[0].row}="Так",D{row[0].row}*E{row[0].row}/10000,0)'
        wv = self._book(admin, c, formulas=False)["Усі статті"]
        rowv = next(r for r in wv.iter_rows(min_row=2) if r[0].value == "Стаття А")
        assert rowv[5].value == 10   # 20000 * 5 / 10000
        # незараховані статті мають 0 балів
        assert next(r for r in wv.iter_rows(min_row=2) if r[0].value == "Стаття В")[5].value == 0

    def test_counted_first_and_conditional_format(self, admin):
        c = self._setup(admin)
        ws = self._book(admin, c)["Усі статті"]
        flags = [r[6].value for r in ws.iter_rows(min_row=2)]
        assert flags == sorted(flags, key=lambda x: x != "Так")       # спочатку зараховані
        cf = [x for rng in ws.conditional_formatting for x in rng.rules]
        assert cf and cf[0].formula == ['$G2="Ні"']

    def test_nomination_sheets_and_general(self, admin):
        c = self._setup(admin)
        wb = self._book(admin, c)
        titles = lambda n: [r[0].value for r in wb[n].iter_rows(min_row=2)]
        assert titles("Кримськотатарська спадщина") == ["Стаття Б"]
        assert titles("Стріткод") == ["Стріт (Київ)"]
        gen = titles("Загальна категорія")
        assert "Стаття Б" not in gen and "Стріт (Київ)" not in gen and "Стаття А" in gen
        row = next(r for r in wb["Усі статті"].iter_rows(min_row=2) if r[0].value == "Стаття Б")
        assert row[7].value == "Кримськотатарська спадщина" and row[12].value == "номінація = Кримськотатарська спадщина"
        # у нових аркушах бали й «Зараховано» посилаються на «Усі статті»
        f = wb["Кримськотатарська спадщина"]["F2"].value
        assert f.startswith("='Усі статті'!F") and wb["Кримськотатарська спадщина"]["G2"].value.startswith("='Усі статті'!G")

    def test_top10_blocks_use_general_only_and_unique_participants(self, admin):
        c = self._setup(admin)
        ws = self._book(admin, c, formulas=False)["Топ 10 створених"]
        first = [ws.cell(r, 1).value for r in range(2, 12) if ws.cell(r, 1).value]
        assert first == ["Стаття А", "Стаття Г"]          # без спецномінацій і без незарахованих
        assert ws["A14"].value.startswith("Рейтинг унікальних учасників")
        uniq = [ws.cell(r, 1).value for r in range(16, 26) if ws.cell(r, 1).value]
        assert uniq == ["Стаття А", "Стаття Г"]
        exp = self._book(admin, c, formulas=False)["Топ 10 поліпшених"]
        assert [exp.cell(r, 1).value for r in range(2, 12) if exp.cell(r, 1).value] == []   # «Нуль» не зараховано

    def test_rankings_sorted_with_live_formulas(self, admin):
        c = self._setup(admin)
        wb = self._book(admin, c)
        ws = wb["Найбільший внесок"]
        assert [x.value for x in ws[1]] == ["Місце", "Учасник", "Зараховано створених", "Зараховано поліпшених",
                                              "Усього зараховано", "Конкурсні бали"]
        assert ws["C2"].value.startswith("=COUNTIFS('Усі статті'!$B$2:$B$9,B2,'Усі статті'!$C$2:$C$9,\"створено\"")
        assert ws["F2"].value == "=SUMIF('Усі статті'!$B$2:$B$9,B2,'Усі статті'!$F$2:$F$9)"
        v = self._book(admin, c, formulas=False)
        by_pts = [(r[1].value, r[5].value) for r in v["Найбільший внесок"].iter_rows(min_row=2)]
        assert by_pts == [("Учасник1", 14), ("UserThree", 6), ("Учасник2", 0)]   # 10+4; 4.2+1.8; виключену не рахуємо
        cnt = [(r[1].value, r[4].value) for r in v["Кількість статей"].iter_rows(min_row=2)]
        assert cnt == [("UserThree", 2), ("Учасник1", 2), ("Учасник2", 0)]   # однакова кількість: за алфавітом

    def test_divisor_setting_saved_and_used(self, admin):
        c = self._setup(admin, pts_div="5000")
        assert next(x for x in wr_get_contests() if x["id"] == c["id"])["pts_div"] == 5000
        v = self._book(admin, c, formulas=False)["Усі статті"]
        assert next(r for r in v.iter_rows(min_row=2) if r[0].value == "Стаття А")[5].value == 20
        f = self._book(admin, c)["Усі статті"]["F2"].value
        assert f.endswith("/5000,0)")
        c2 = self._setup(admin, pts_div="0")                      # некоректне значення = 10000
        assert next(x for x in wr_get_contests() if x["id"] == c2["id"])["pts_div"] == 10000

    def test_no_nominations_no_general_sheet(self, admin):
        c = make_contest(admin)
        admin.post(f"/api/results/{c['id']}", json={"Учасник1": {"bytes": 9000, "edits": 1, "articles": 1,
                                                                  "perProject": {self.HOST: {"list": [
                                                                      {"title": "Т", "bytes": 9000, "created": True}]}}}})
        wb = self._book(admin, c)
        assert wb.sheetnames == ["Усі статті", "Топ 10 створених", "Топ 10 поліпшених",
                                 "Найбільший внесок", "Кількість статей"]

    def test_discovered_nominations_without_config(self, admin):
        c = self._setup(admin, nominations="")
        wb = self._book(admin, c)
        assert "Кримськотатарська спадщина" in wb.sheetnames and "Стріткод" in wb.sheetnames

    def test_localized_en(self, admin):
        c = self._setup(admin)
        admin.get("/?lang=en")
        wb = self._book(admin, c)
        assert wb.sheetnames[0] == "All articles" and "Biggest contribution" in wb.sheetnames
        ws = wb["All articles"]
        assert ws["G2"].value in ("Yes", "No") and ws["C2"].value in ("created", "expanded")
        assert '"Yes"' in ws["F2"].value
        admin.get("/?lang=uk")

    def test_no_data_message(self, admin):
        pytest.importorskip("xlsxwriter")
        c = make_contest(admin)
        r = admin.get(f"/export/{c['id']}/results.xlsx")
        assert r.status_code == 409 and "Перевірити внесок" in r.data.decode("utf-8")

    def test_admin_only(self, admin):
        c = self._setup(admin)
        login_as(admin, "jury1", "jurypass")
        assert admin.get(f"/export/{c['id']}/results.xlsx").status_code in (302, 401, 403)
        admin.get("/logout")
        assert admin.get(f"/export/{c['id']}/results.xlsx").status_code in (302, 401, 403)

    def test_button_visible_for_admin(self, admin):
        c = make_contest(admin)
        html = admin.get(f"/?view=analysis&contest={c['id']}").data.decode("utf-8")
        assert f'id="xlsxbtn"' in html and f"/export/{c['id']}/results.xlsx" in html

    def test_cell_text_sanitised(self, admin):
        c = make_contest(admin)
        admin.post(f"/api/results/{c['id']}", json={"Учасник1": {"bytes": 9000, "edits": 1, "articles": 1,
                                                                  "perProject": {self.HOST: {"list": [
                                                                      {"title": "=SUM(1)\x0b" + "я" * 40000,
                                                                       "bytes": 9000, "created": True}]}}}})
        ws = self._book(admin, c)["Усі статті"]
        assert ws["A2"].data_type == "s" and ws["A2"].value.startswith("=SUM(1)") and "\x0b" not in ws["A2"].value
        assert len(ws["A2"].value) <= 32000


class TestCopyvios:
    """Перевірка статті на копівіо через Copyvios: збереження, права, розбір відповіді, інтерфейс."""

    @staticmethod
    def _fake(conf=0.31, url="https://example.org/src", violation="none"):
        return lambda host, title: {"confidence": conf, "url": url, "violation": violation}

    def test_check_stores_and_state_returns(self, admin, monkeypatch):
        c = make_contest(admin)
        monkeypatch.setattr(wr, "copyvios_fetch", self._fake(0.8, "https://x.org/a", "suspected"))
        r = admin.post("/api/copyvio", json={"contest": c["id"], "participant": "Учасник1",
                                            "article": "Стаття А", "host": "uk.wikipedia.org"})
        assert r.status_code == 200 and r.get_json()["result"]["confidence"] == 0.8
        st = admin.get(f"/api/state/{c['id']}").get_json()
        cv = st["copyvio"]["Учасник1||Стаття А"]
        assert cv["confidence"] == 0.8 and cv["url"] == "https://x.org/a" and cv["violation"] == "suspected"
        assert cv["by"] and cv["checked"]
        # повторна перевірка перезаписує результат
        monkeypatch.setattr(wr, "copyvios_fetch", self._fake(0.1))
        admin.post("/api/copyvio", json={"contest": c["id"], "participant": "Учасник1",
                                         "article": "Стаття А", "host": "uk.wikipedia.org"})
        assert admin.get(f"/api/state/{c['id']}").get_json()["copyvio"]["Учасник1||Стаття А"]["confidence"] == 0.1

    def test_embedded_in_page_and_tab_replaces_preview(self, admin, monkeypatch):
        c = make_contest(admin)
        monkeypatch.setattr(wr, "copyvios_fetch", self._fake(0.5))
        admin.post("/api/copyvio", json={"contest": c["id"], "participant": "Учасник2",
                                         "article": "Т", "host": "uk.wikipedia.org"})
        html = admin.get(f"/?view=analysis&contest={c['id']}").data.decode("utf-8")
        assert '"Учасник2||Т"' in html
        assert "['copyvio',T.tab_cv,T.tip_tab_cv]" in html and "['preview'," not in html

    def test_jury_with_access_can_check_others_cannot(self, admin, monkeypatch):
        c = make_contest(admin)
        make_jury(admin)
        monkeypatch.setattr(wr, "copyvios_fetch", self._fake())
        body = {"contest": c["id"], "participant": "Учасник1", "article": "Ст", "host": "uk.wikipedia.org"}
        login_as(admin, "jury1", "jurypass")
        assert admin.post("/api/copyvio", json=body).status_code == 403   # не додано до конкурсу
        login_as(admin, "admin", "admin")
        add_jury_to_contest(admin, c, "jury1")
        login_as(admin, "jury1", "jurypass")
        assert admin.post("/api/copyvio", json=body).status_code == 200
        admin.get("/logout")
        assert admin.post("/api/copyvio", json=body).status_code in (302, 401, 403)

    def test_rejects_unknown_participant_or_empty_article(self, admin, monkeypatch):
        c = make_contest(admin)
        monkeypatch.setattr(wr, "copyvios_fetch", self._fake())
        assert admin.post("/api/copyvio", json={"contest": c["id"], "participant": "Хтось",
                                               "article": "Ст", "host": "uk.wikipedia.org"}).status_code == 400
        assert admin.post("/api/copyvio", json={"contest": c["id"], "participant": "Учасник1",
                                               "article": " ", "host": "uk.wikipedia.org"}).status_code == 400

    def test_failure_returns_error_and_stores_nothing(self, admin, monkeypatch):
        c = make_contest(admin)
        def boom(host, title):
            raise RuntimeError("Copyvios недоступний")
        monkeypatch.setattr(wr, "copyvios_fetch", boom)
        r = admin.post("/api/copyvio", json={"contest": c["id"], "participant": "Учасник1",
                                            "article": "Ст", "host": "uk.wikipedia.org"})
        assert r.status_code == 502 and "недоступний" in r.get_json()["error"]
        assert admin.get(f"/api/state/{c['id']}").get_json()["copyvio"] == {}

    def test_fetch_builds_request_and_parses(self, monkeypatch):
        seen = {}
        class Resp:
            def __init__(self, body): self.body = body
            def read(self): return self.body
            def __enter__(self): return self
            def __exit__(self, *a): return False
        def fake_open(req, timeout=None):
            seen["url"], seen["ua"], seen["timeout"] = req.full_url, req.get_header("User-agent"), timeout
            return Resp(json.dumps({"status": "ok", "best": {"url": "https://s.org/1", "confidence": 0.3055,
                                                            "violation": "none"}}).encode("utf-8"))
        monkeypatch.setattr(wr.urllib.request, "urlopen", fake_open)
        res = wr.copyvios_fetch("uk.wikipedia.org", "Сальо Людвиг Ількович")
        assert res == {"confidence": 0.3055, "url": "https://s.org/1", "violation": "none"}
        u = wr.urllib.parse.urlparse(seen["url"]); q = wr.urllib.parse.parse_qs(u.query)
        assert u.netloc == "copyvios.toolforge.org" and u.path == "/api.json"
        assert q["lang"] == ["uk"] and q["project"] == ["wikipedia"] and q["action"] == ["search"]
        assert q["title"] == ["Сальо Людвиг Ількович"] and q["use_engine"] == ["1"] and q["use_links"] == ["1"]
        assert "wikirank" in seen["ua"] and seen["timeout"] >= 60

    def test_fetch_no_match_and_errors(self, monkeypatch):
        class Resp:
            def __init__(self, d): self.d = d
            def read(self): return json.dumps(self.d).encode("utf-8")
            def __enter__(self): return self
            def __exit__(self, *a): return False
        monkeypatch.setattr(wr.urllib.request, "urlopen", lambda req, timeout=None: Resp({"status": "ok", "best": None}))
        assert wr.copyvios_fetch("uk.wikipedia.org", "Х") == {"confidence": 0.0, "url": "", "violation": "none"}
        monkeypatch.setattr(wr.urllib.request, "urlopen",
                            lambda req, timeout=None: Resp({"status": "error", "error": {"code": "x", "info": "Page not found"}}))
        with pytest.raises(RuntimeError, match="Page not found"):
            wr.copyvios_fetch("uk.wikipedia.org", "Х")
        with pytest.raises(ValueError):
            wr.copyvios_fetch("evil.example.com", "Х")            # лише проєкти Вікімедіа

    def test_i18n_keys_in_all_languages(self):
        for l in ("uk", "en", "pl"):
            for k in ("tab_cv", "tip_tab_cv", "cv_check", "cv_recheck", "cv_show", "cv_none", "cv_run", "cv_err",
                      "cv_best", "cv_checked", "cv_pct", "cv_open", "cv_lvl_none", "cv_lvl_possible",
                      "cv_lvl_suspected", "cv_hint", "tip_cv_chip"):
                assert wr.T[l].get(k), (l, k)


class TestSpecialNominations:
    def test_nomination_settings_saved(self, admin):
        c = make_contest(admin)
        admin.post("/admin/contest/save", data={
            "id": c["id"], "name": c["name"],
            "projects": "https://uk.wikivoyage.org/wiki/Головна_сторінка",
            "participants": "Учасник1", "formula": "bytes / 1000",
            "template": "https://uk.wikivoyage.org/wiki/Шаблон:Test_2026",
            "start": "2026-01-01", "end": "2026-12-31",
            "nom_param": "номінація",
            "nominations": "Крим = кримськотатарська спадщина; кримськотатарська\n\n  Нові постаті  \n",
        })
        saved = next(x for x in wr_get_contests() if x["id"] == c["id"])
        assert saved["nom_param"] == "номінація"
        assert saved["nominations"] == "Крим = кримськотатарська спадщина; кримськотатарська\nНові постаті"

    def test_scores_csv_has_nomination_column(self, admin):
        c = make_contest(admin)
        admin.post("/api/score", json={"contest": c["id"], "participant": "Учасник1",
                                       "article": "Стаття А", "value": 3})
        import json as _j
        with wr.app.app_context():
            wr.db().execute("INSERT OR REPLACE INTO results VALUES(?,?,?)",
                (c["id"], _j.dumps({"Учасник1": {"perProject": {"uk.wikivoyage.org": {"list": [
                    {"title": "Стаття А", "bytes": 4000, "created": True, "noms": ["Крим"]}]}}}}), 0))
            wr.db().commit()
        text = admin.get(f"/export/{c['id']}/scores.csv").data.decode("utf-8-sig")
        assert "Спецномінації" in text.splitlines()[0] and "Крим" in text


# ── Доступність: axe-core у реальному браузері (пропускається, якщо немає playwright/axe/Chrome) ──
class TestAccessibility:
    AXE = os.environ.get("AXE_JS", "/home/claude/a11y/node_modules/axe-core/axe.min.js")

    def _run(self, client_app, urls):
        sync = pytest.importorskip("playwright.sync_api")
        if not os.path.exists(self.AXE):
            pytest.skip("axe-core не знайдено (AXE_JS)")
        import threading
        from werkzeug.serving import make_server
        srv = make_server("127.0.0.1", 5077, wr.app)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        out = {}
        try:
            with sync.sync_playwright() as p:
                chrome = next((c for c in ("/usr/bin/google-chrome", "/usr/bin/chromium") if os.path.exists(c)), None)
                if not chrome:
                    pytest.skip("Chrome не знайдено")
                br = p.chromium.launch(executable_path=chrome, args=["--no-sandbox"])
                pg = br.new_page()
                pg.goto("http://127.0.0.1:5077/login")
                pg.fill("input[name=login]", "admin")
                pg.fill("input[name=password]", "admin")
                pg.click("button.btn-p")
                axe = open(self.AXE).read()
                for u in urls:
                    pg.goto("http://127.0.0.1:5077" + u)
                    pg.wait_for_timeout(400)
                    pg.evaluate(axe)
                    r = pg.evaluate("axe.run(document,{runOnly:{type:'tag',values:['wcag2a','wcag2aa','wcag21a','wcag21aa','wcag22aa']}})")
                    out[u] = [(v["id"], len(v["nodes"])) for v in r["violations"]]
                br.close()
        finally:
            srv.shutdown()
        return out

    def test_axe_no_violations(self, client):
        # адмін за замовчуванням створюється в init_db (admin/admin у тестовому середовищі)
        res = self._run(client, ["/", "/?view=admin"])
        assert all(not v for v in res.values()), res


class TestAiSigns:
    """Ознаки ШІ-тексту та перевірка джерел: аналіз, збереження, права, інтерфейс."""

    @staticmethod
    def _lc(mapping=None):
        return lambda urls: {u: (mapping or {}).get(u, "ok") for u in urls}

    def test_strong_artifacts_detected(self):
        txt = ("Текст[https://x.org/a?utm_source=chatgpt.com] :contentReference[oaicite:0]{index=0}\n"
               "```\nкод\n```\nI hope this helps! Дата 2025-XX-XX")
        r = wr.ai_analyze(txt, "full", self._lc())
        codes = {f["code"] for f in r["findings"]}
        assert {"utm", "refmark", "fence", "speech", "placeholder"} <= codes
        assert r["level"] == "signs"

    def test_clean_text_has_no_signs(self):
        r = wr.ai_analyze("Звичайний текст зі [[сторінкою]] та https://example.org/doc", "full", self._lc())
        assert r["level"] == "none" and r["findings"] == [] and r["links"]["checked"] == 1

    def test_weak_markdown_only_is_hint(self):
        r = wr.ai_analyze("## Розділ\n**жирний** текст\n---\n", "full", self._lc())
        assert r["level"] == "check" and all(f["severity"] == "weak" for f in r["findings"])

    def test_dead_links_levels(self):
        urls = [f"https://s{i}.org/p" for i in range(3)]
        m = {u: "dead:404" for u in urls}
        r = wr.ai_analyze(" ".join(urls), "full", self._lc(m))
        assert len(r["links"]["dead"]) == 3 and r["level"] == "signs"
        r1 = wr.ai_analyze(urls[0], "full", self._lc({urls[0]: "dead:404"}))
        assert r1["level"] == "check"
        r2 = wr.ai_analyze(urls[0], "full", self._lc({urls[0]: "unsure:403"}))
        assert r2["level"] == "none" and r2["links"]["unsure"] == 1

    def test_wikimedia_and_archive_links_skipped(self):
        urls, _, _ = wr.ai_extract("https://uk.wikipedia.org/wiki/A https://web.archive.org/web/1/x https://a.org/b).")
        assert urls == ["https://a.org/b"]

    def test_isbn_and_doi(self):
        assert wr._isbn_ok("978-0-306-40615-7") and not wr._isbn_ok("978-0-306-40615-8")
        assert wr._isbn_ok("0-306-40615-2") and not wr._isbn_ok("0-306-40615-3")
        txt = "{{cite book|isbn=978-0-306-40615-8|doi=10.1000/xyz}}"
        r = wr.ai_analyze(txt, "full", self._lc({"https://doi.org/10.1000/xyz": "dead:404"}))
        kinds = {(i["kind"]) for i in r["ids"]}
        assert kinds == {"DOI", "ISBN"} and r["level"] == "check"

    def test_link_checker_blocks_private_hosts(self):
        assert wr.check_link("http://127.0.0.1/x") == "skip"
        assert wr.check_link("ftp://example.org/x") == "skip"

    def test_added_lines_parser(self):
        p = wr._AddedLines()
        p.feed('<table><tr><td class="diff-addedline"><div>новий <ins>текст</ins></div></td>'
               '<td class="diff-deletedline">старий</td></tr></table>')
        assert p.out == ["новий текст"]

    def test_store_state_and_ui(self, admin, monkeypatch):
        c = make_contest(admin)
        monkeypatch.setattr(wr, "ai_fetch_text", lambda *a: ("oai_citation x", "full"))
        monkeypatch.setattr(wr, "ai_check_links", self._lc())
        body = {"contest": c["id"], "participant": "Учасник1", "article": "Стаття А", "host": "uk.wikipedia.org"}
        r = admin.post("/api/aisigns", json=body)
        assert r.status_code == 200 and r.get_json()["result"]["level"] == "signs"
        a = admin.get(f"/api/state/{c['id']}").get_json()["aisigns"]["Учасник1||Стаття А"]
        assert a["level"] == "signs" and a["by"] and a["findings"][0]["code"] == "refmark"
        html = admin.get(f"/?view=analysis&contest={c['id']}").data.decode("utf-8")
        assert '"Учасник1||Стаття А"' in html and "['ai',T.tab_ai,T.tip_tab_ai]" in html

    def test_access_bad_input_and_failure(self, admin, monkeypatch):
        c = make_contest(admin)
        make_jury(admin)
        body = {"contest": c["id"], "participant": "Учасник1", "article": "Ст", "host": "uk.wikipedia.org"}
        assert admin.post("/api/aisigns", json={**body, "participant": "Хтось"}).status_code == 400
        def boom(*a):
            raise RuntimeError("page not found")
        monkeypatch.setattr(wr, "ai_fetch_text", boom)
        assert admin.post("/api/aisigns", json=body).status_code == 502
        assert admin.get(f"/api/state/{c['id']}").get_json()["aisigns"] == {}
        login_as(admin, "jury1", "jurypass")
        assert admin.post("/api/aisigns", json=body).status_code == 403

    def test_fetch_rejects_foreign_host(self):
        import pytest
        with pytest.raises(ValueError):
            wr.ai_fetch_text("evil.example.com", "A", True, None)

    def test_i18n_keys(self):
        keys = set(wr._AIS["uk"])
        assert keys == set(wr._AIS["en"]) == set(wr._AIS["pl"])


class TestAiBulk:
    def test_links_flag_skips_checks(self):
        called = []
        r = wr.ai_analyze("https://a.org/x ISBN 978-0-306-40615-8", "full",
                          lambda urls: called.append(urls) or {}, links=False)
        assert not called and r["links"]["skipped"] and r["links"]["checked"] == 0
        assert [i["kind"] for i in r["ids"]] == ["ISBN"]

    def test_route_passes_flag_and_ui_present(self, admin, monkeypatch):
        c = make_contest(admin)
        monkeypatch.setattr(wr, "ai_fetch_text", lambda *a: ("https://a.org/x", "full"))
        def boom(urls):
            raise AssertionError("links must not be checked")
        monkeypatch.setattr(wr, "ai_check_links", boom)
        r = admin.post("/api/aisigns", json={"contest": c["id"], "participant": "Учасник1",
                                            "article": "С", "host": "uk.wikipedia.org", "links": False})
        assert r.status_code == 200 and r.get_json()["result"]["links"]["skipped"] is True
        html = admin.get(f"/?view=analysis&contest={c['id']}").data.decode("utf-8")
        assert 'id="aibulk"' in html and "runAiBulk" in html

    def test_bulk_i18n(self):
        for k in ("ai_bulk", "ai_bulk_stop", "ai_bulk_nolinks", "ai_nolinks_note", "tip_ai_bulk"):
            assert all(k in wr.T[l] for l in ("uk", "en", "pl"))


class TestTranslations:
    """Переклади: відповідники en/ru, ознаки перекладу, збереження, експорт XLSX."""

    @staticmethod
    def _fake_api(data):
        """data: {title_uk: {...}} -> імітація api.php для tr_collect."""
        def fake(host, params):
            if host == "www.wikidata.org":
                q = params["ids"]
                sl = {}
                if data.get("en_title"):
                    sl["enwiki"] = {"title": data["en_title"]}
                if data.get("ru_title"):
                    sl["ruwiki"] = {"title": data["ru_title"]}
                return {"entities": {q: {"sitelinks": sl}}}
            if host == "uk.wikipedia.org":
                if params.get("prop") == "info|pageprops|langlinks":
                    return {"query": {"pages": [{"title": params["titles"], "length": data["uk"],
                                                 "pageprops": {"wikibase_item": "Q42"}}]}}
                if params.get("prop") == "revisions" and params.get("rvdir") == "newer":
                    return {"query": {"pages": [{"revisions": [{"revid": 1, "timestamp": "2026-03-01T10:00:00Z",
                            "user": "U", "comment": data.get("comment", ""), "tags": data.get("tags", [])}]}]}}
                if params.get("prop") == "templates":
                    pages = [{"ns": 0, "title": params["titles"].split("|")[0]}]
                    if data.get("tpl"):
                        pages.append({"ns": 1, "title": "Обговорення:X",
                                      "templates": [{"ns": 10, "title": "Шаблон:" + data["tpl"]}]})
                    return {"query": {"pages": pages}}
                if params.get("prop") == "revisions":
                    return {"query": {"pages": [{"revisions": [{"slots": {"main": {"content": data.get("talk", "")}}}]}]}}
            if host in ("en.wikipedia.org", "ru.wikipedia.org"):
                n = data.get(host[:2])
                return {"query": {"pages": [{"title": params["titles"], "length": n}]}}
            raise AssertionError((host, params))
        return fake

    def test_evidence_levels_and_lang(self):
        ev, lang, conf = wr.tr_evidence({"tags": ["contenttranslation"], "comment": ""}, [], "")
        assert conf == "high" and lang == "" and ev[0]["kind"] == "tag"
        ev, lang, conf = wr.tr_evidence({"tags": [], "comment": "Переклад з [[:en:Foo]]"}, [], "")
        assert conf == "mid" and lang == "en"
        ev, lang, conf = wr.tr_evidence({"tags": [], "comment": "переклад з російської"}, [], "")
        assert lang == "ru" and conf == "mid"
        ev, lang, conf = wr.tr_evidence({"tags": [], "comment": "Створення"}, ["Перекладена стаття"], "de")
        assert conf == "high" and lang == "de"
        ev, lang, conf = wr.tr_evidence({"tags": ["visualeditor"], "comment": "Створення статті"}, [], "")
        assert ev == [] and conf == "none"

    def test_collect_full(self, monkeypatch):
        d = {"uk": 5000, "en_title": "Foo", "ru_title": "Фу", "en": 4000, "ru": 6000,
             "tags": ["contenttranslation"], "comment": "Створено шляхом перекладу «[[:en:Foo]]»"}
        monkeypatch.setattr(wr, "_api_json", self._fake_api(d))
        r = wr.tr_collect("Фу-стаття")
        assert r["qid"] == "Q42" and r["uk"]["bytes"] == 5000 and r["en"]["bytes"] == 4000
        assert r["ru"]["url"].startswith("https://ru.wikipedia.org/wiki/")
        assert r["translated"] and r["src_lang"] == "en" and r["confidence"] == "high"

    def test_collect_template_lang_and_missing_versions(self, monkeypatch):
        d = {"uk": 100, "tpl": "Перекладена стаття", "talk": "{{Перекладена стаття|pl|Bar|коментар}}"}
        monkeypatch.setattr(wr, "_api_json", self._fake_api(d))
        r = wr.tr_collect("Бар")
        assert r["en"] is None and r["ru"] is None
        assert r["src_lang"] == "pl" and r["confidence"] == "high"
        assert [e["kind"] for e in r["evidence"]] == ["template"]

    def test_api_route_store_and_rights(self, admin, monkeypatch):
        c = make_contest(admin)
        make_jury(admin)
        monkeypatch.setattr(wr, "_api_json", self._fake_api({"uk": 10, "en_title": "A", "en": 5}))
        body = {"contest": c["id"], "participant": "Учасник1", "article": "Стаття А", "host": "uk.wikipedia.org"}
        r = admin.post("/api/translation", json=body)
        assert r.status_code == 200 and r.get_json()["result"]["en"]["bytes"] == 5
        assert "Учасник1||Стаття А" in admin.get(f"/api/state/{c['id']}").get_json()["trkeys"]
        assert admin.post("/api/translation", json={**body, "host": "en.wikipedia.org"}).status_code == 400
        assert admin.post("/api/translation", json={**body, "participant": "Хтось"}).status_code == 400
        login_as(admin, "jury1", "jurypass")
        assert admin.post("/api/translation", json=body).status_code == 403

    def test_api_failure_stores_nothing(self, admin, monkeypatch):
        c = make_contest(admin)
        def boom(*a, **k):
            raise RuntimeError("page not found")
        monkeypatch.setattr(wr, "_api_json", boom)
        r = admin.post("/api/translation", json={"contest": c["id"], "participant": "Учасник1",
                                                 "article": "Х", "host": "uk.wikipedia.org"})
        assert r.status_code == 502
        assert admin.get(f"/api/state/{c['id']}").get_json()["trkeys"] == []

    def test_foreign_host_rejected(self):
        import pytest
        with pytest.raises(ValueError):
            wr._api_json("evil.example.com", {})

    def test_ui_buttons_present(self, admin):
        c = make_contest(admin)
        html = admin.get(f"/?view=analysis&contest={c['id']}").data.decode("utf-8")
        assert 'id="trbulk"' in html and "runTrBulk" in html

    def test_i18n_keys(self):
        assert set(wr._TR["uk"]) == set(wr._TR["en"]) == set(wr._TR["pl"])
        assert all(len(wr._TR[l]["tr_h"]) == 20 for l in ("uk", "en", "pl"))

    def test_export_requires_data_then_builds(self, admin, monkeypatch, tmp_path):
        c = make_contest(admin)
        assert admin.get(f"/export/{c['id']}/translations.xlsx").status_code == 409
        # імітуємо збережені результати перевірки внеску з однією створеною статтею
        import json as _j
        with wr.app.app_context():
            wr.db().execute("INSERT OR REPLACE INTO results(contest_id, data) VALUES(?,?)",
                            (c["id"], _j.dumps({"Учасник1": {"bytes": 5000, "perProject": {"uk.wikipedia.org": {
                                "list": [{"title": "Стаття А", "bytes": 5000, "created": True},
                                         {"title": "Доповнена", "bytes": 800, "created": False}]}}}})))
            wr.db().commit()
        monkeypatch.setattr(wr, "_api_json", self._fake_api(
            {"uk": 5000, "en_title": "A", "en": 4000, "tags": ["contenttranslation"], "comment": "[[:en:A]] переклад"}))
        admin.post("/api/translation", json={"contest": c["id"], "participant": "Учасник1",
                                             "article": "Стаття А", "host": "uk.wikipedia.org"})
        r = admin.get(f"/export/{c['id']}/translations.xlsx")
        assert r.status_code == 200
        import io, openpyxl
        tt = wr.T["uk"]
        wb = openpyxl.load_workbook(io.BytesIO(r.data))
        assert wb.sheetnames == [tt["tr_s_sum"], tt["tr_s_all"], tt["tr_s_cmp"], tt["tr_s_both"], tt["tr_s_mark"]]
        ws = wb[tt["tr_s_all"]]
        row = [c_.value for c_ in ws[5]]
        assert row[0] == "Стаття А" and row[3] == 5000 and row[4] == 4000 and row[5] is None
        assert row[11] == "en" and row[16] == "Учасник1" and row[18] == tt["tr_conf_high"]
        assert row[6] == '=IF(E5="","",D5-E5)' and row[12].startswith("https://uk.wikipedia.org/wiki/")
        assert [c_.value for c_ in ws[4]][:4] == ["Стаття українською", "Номінація", "Дата створення", "UA, байт"]
        assert ws.max_row == 5   # «доповнена» стаття не потрапила
        assert wb[tt["tr_s_mark"]].max_row == 5 and wb[tt["tr_s_both"]].max_row == 4


class TestTranslationsXlsxLayout:
    def _rows(self):
        def row(u, title, uk, en, ru, tags, cm, nom="", nk=()):
            ev, l, conf = wr.tr_evidence({"tags": tags, "comment": cm}, [], "")
            mk = lambda c, b: {"title": title, "url": f"https://{c}.wikipedia.org/wiki/x", "bytes": b} if b else None
            return {"user": u, "title": title, "nom": nom or "Загальна", "nk": list(nk), "data": {
                "qid": "Q1", "uk": {"title": title, "url": "https://uk.wikipedia.org/wiki/x", "bytes": uk},
                "en": mk("en", en), "ru": mk("ru", ru), "collected": "2026-12-02 10:00",
                "first": {"ts": "2026-07-15T10:00:00Z", "comment": cm, "tags": tags},
                "evidence": ev, "translated": bool(ev), "src_lang": l, "confidence": conf}}
        return [row("А", "Мала", 300, None, None, [], ""),
                row("А", "Велика", 5000, 4000, 3000, ["contenttranslation"], "[[:ru:X]]", "Спадщина", ["sp"]),
                row("Б", "Середня", 900, 1000, 800, [], "переклад з англійської", "Спадщина; Вулиці", ["sp", "st"])]

    def test_sorted_and_sheets_and_recalc(self, tmp_path):
        import io, openpyxl, subprocess, shutil
        t = wr.T["uk"]
        data = wr.build_translations_xlsx({"name": "Конкурс"}, self._rows(), 5, t, [("sp", "Спадщина"), ("st", "Вулиці")])
        wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True)
        ws = wb[t["tr_s_all"]]
        assert [ws.cell(r, 1).value for r in (5, 6, 7)] == ["Велика", "Середня", "Мала"]   # за UA, байт ↓
        assert ws["H5"].value == 25.0 and ws["K5"].value == "Так" and ws["K7"].value == "—"
        assert wb[t["tr_s_both"]].max_row == 5 and wb[t["tr_s_cmp"]].max_row == 6
        sm = wb[t["tr_s_sum"]]
        vals = {sm.cell(r, 1).value: sm.cell(r, 2).value for r in range(6, 16)}
        assert vals[t["tr_r_total"]] == 5 and vals[t["tr_r_either"]] == 2 and vals[t["tr_r_mark"]] == 2
        noms = {sm.cell(r, 7).value: sm.cell(r, 8).value for r in range(6, 9)}
        assert noms == {"Загальна": 1, "Спадщина": 2, "Вулиці": 1}
        if shutil.which("soffice"):
            p = tmp_path / "t.xlsx"
            p.write_bytes(data)
            subprocess.run(["soffice", "--headless", "--convert-to", "xlsx", "--outdir", str(tmp_path / "o"), str(p)],
                           capture_output=True, timeout=120)
            b = openpyxl.load_workbook(tmp_path / "o" / "t.xlsx", data_only=True)
            for w in wb.worksheets:
                for row_ in w.iter_rows():
                    for c in row_:
                        v2 = b[w.title][c.coordinate].value
                        if c.value in (None, "") and v2 in (None, ""):
                            continue
                        assert c.value == v2 or (isinstance(c.value, (int, float)) and abs(c.value - v2) < 1e-9), (w.title, c.coordinate, c.value, v2)

    def test_autosummary_is_not_evidence(self):
        ev, lang, conf = wr.tr_evidence({"tags": [], "comment": "Створена сторінка: Стаття про переклад [[:en:X]]"}, [], "")
        assert ev == [] and conf == "none"
        ev, lang, conf = wr.tr_evidence({"tags": [], "comment": "Створено шляхом перекладу сторінки «[[:ru:Special:Redirect/revision/1|Х]]»"}, [], "")
        assert lang == "ru" and conf == "mid"


class TestCvBulk:
    def test_ui_and_i18n(self, admin):
        c = make_contest(admin)
        html = admin.get(f"/?view=analysis&contest={c['id']}").data.decode("utf-8")
        assert 'id="cvbulk"' in html and "runCvBulk" in html
        assert html.index('id="aibulk"') < html.index('id="cvbulk"') < html.index('id="trbulk"')
        assert set(wr._CVB["uk"]) == set(wr._CVB["en"]) == set(wr._CVB["pl"])


class TestCvTopAndAdded:
    def test_levels(self):
        assert [wr._cv_level(x) for x in (0.0, 0.39, 0.4, 0.74, 0.75)] == ["none", "none", "possible", "possible", "suspected"]

    def test_added_estimate_subtracts_baseline(self, monkeypatch):
        calls = []
        monkeypatch.setattr(wr, "cv_revisions", lambda h, t, s, e: (100, 200))
        def fake_fetch(host, title, oldid=None):
            calls.append(("search", oldid))
            return {"confidence": 0.8, "url": "https://src.example/x", "violation": "suspected"}
        def fake_cmp(host, url, oldid):
            calls.append(("compare", oldid, url))
            return 0.3
        monkeypatch.setattr(wr, "copyvios_fetch", fake_fetch)
        monkeypatch.setattr(wr, "copyvios_compare", fake_cmp)
        r = wr.copyvios_fetch_added("uk.wikipedia.org", "А", "2026-07-01", "2026-08-16")
        assert calls == [("search", 200), ("compare", 100, "https://src.example/x")]
        assert r["scope"] == "added" and r["full"] == 0.8 and r["base"] == 0.3
        assert abs(r["confidence"] - 0.5) < 1e-9 and r["violation"] == "possible"

    def test_added_old_text_only_gives_zero(self, monkeypatch):
        monkeypatch.setattr(wr, "cv_revisions", lambda *a: (100, 200))
        monkeypatch.setattr(wr, "copyvios_fetch", lambda h, t, oldid=None: {"confidence": 0.7, "url": "https://s/x", "violation": "possible"})
        monkeypatch.setattr(wr, "copyvios_compare", lambda h, u, o: 0.72)
        r = wr.copyvios_fetch_added("uk.wikipedia.org", "А", "2026-07-01", None)
        assert r["confidence"] == 0 and r["violation"] == "none"

    def test_no_baseline_revision_uses_full(self, monkeypatch):
        monkeypatch.setattr(wr, "cv_revisions", lambda *a: (None, 200))
        monkeypatch.setattr(wr, "copyvios_fetch", lambda h, t, oldid=None: {"confidence": 0.6, "url": "https://s/x", "violation": "possible"})
        def boom(*a):
            raise AssertionError("no compare without baseline")
        monkeypatch.setattr(wr, "copyvios_compare", boom)
        assert wr.copyvios_fetch_added("uk.wikipedia.org", "А", "2026-07-01", None)["confidence"] == 0.6

    def test_route_modes_and_storage(self, admin, monkeypatch):
        c = make_contest(admin)
        monkeypatch.setattr(wr, "copyvios_fetch", lambda h, t, oldid=None: {"confidence": 0.2, "url": "", "violation": "none"})
        monkeypatch.setattr(wr, "copyvios_fetch_added", lambda h, t, s, e: {
            "confidence": 0.5, "url": "https://s/x", "violation": "possible", "scope": "added", "full": 0.8, "base": 0.3})
        body = {"contest": c["id"], "participant": "Учасник1", "host": "uk.wikipedia.org"}
        admin.post("/api/copyvio", json={**body, "article": "Нова", "created": True})
        admin.post("/api/copyvio", json={**body, "article": "Дод", "created": False})
        cv = admin.get(f"/api/state/{c['id']}").get_json()["copyvio"]
        assert cv["Учасник1||Нова"]["confidence"] == 0.2 and "scope" not in cv["Учасник1||Нова"]
        d = cv["Учасник1||Дод"]
        assert d["scope"] == "added" and d["full"] == 0.8 and d["base"] == 0.3 and d["confidence"] == 0.5

    def test_top_selection(self, admin):
        c = make_contest(admin)
        import json as _j
        lst = [{"title": f"Н{i}", "bytes": 3000, "created": True} for i in range(1, 5)] + \
              [{"title": f"Д{i}", "bytes": 2000, "created": False} for i in range(1, 4)]
        with wr.app.app_context():
            wr.db().execute("INSERT OR REPLACE INTO results(contest_id, data) VALUES(?,?)",
                            (c["id"], _j.dumps({"Учасник1": {"bytes": 20000, "perProject": {"uk.wikipedia.org": {"list": lst}}}})))
            scores = {"Н1": 5, "Н2": 9, "Н3": 7, "Н4": 0, "Д1": 4, "Д2": 8, "Д3": 6}
            for title, sc in scores.items():
                wr.db().execute("INSERT OR REPLACE INTO article_reviews VALUES(?,?,?,?)", (c["id"], "Учасник1", title, "jury1"))
                wr.db().execute("INSERT OR REPLACE INTO article_scores VALUES(?,?,?,?,?)", (c["id"], "Учасник1", title, "jury1", sc))
            wr.db().commit()
        r = admin.get(f"/api/copyvio_top?contest={c['id']}&n=2").get_json()
        assert [a["title"] for a in r["created"]] == ["Н2", "Н3"]        # Н4 має нульову оцінку: не рахується
        assert [a["title"] for a in r["expanded"]] == ["Д2", "Д3"]
        assert r["created"][0]["host"] == "uk.wikipedia.org" and r["created"][0]["created"] is True
        assert admin.get("/api/copyvio_top?contest=nope").status_code in (403, 404)

    def test_ui_has_top_input(self, admin):
        c = make_contest(admin)
        html = admin.get(f"/?view=analysis&contest={c['id']}").data.decode("utf-8")
        assert 'id="cvtop"' in html and "copyvio_top" in html


class TestRevertsNotCounted:
    def test_page_has_revert_filter(self, admin):
        c = make_contest(admin)
        html = admin.get(f"/?view=analysis&contest={c['id']}").data.decode("utf-8")
        for tag in ("mw-rollback", "mw-undo", "mw-manual-revert"):
            assert tag in html
        assert "ucprop:'title|timestamp|sizediff|flags|ids|comment|tags'" in html
        assert "all.filter(c=>!isRevert(c))" in html and "if(isRevert(r))return;" in html

    def test_filter_logic_in_node(self, admin, tmp_path):
        import re, subprocess, shutil
        if not shutil.which("node"):
            return
        c = make_contest(admin)
        html = admin.get(f"/?view=analysis&contest={c['id']}").data.decode("utf-8")
        js = "\n".join(re.findall(r"<script[^>]*>(.*?)</script>", html, re.S))
        m = re.search(r"const REVERT_TAGS=.*?\nfunction isRevert\(x\)\{.*?\n\}\n", js, re.S)
        assert m
        code = m.group(0) + """
const contribs=[{title:'А',sizediff:5000,tags:['mw-rollback']},{title:'Б',sizediff:300,tags:['visualeditor']},
 {title:'В',sizediff:4000,tags:['mw-undo']},{title:'Г',sizediff:700},{title:'Д',sizediff:900,tags:['mw-manual-revert']},
 {title:'Е',sizediff:2500,comment:'Скасовано редагування 123 користувача X'},{title:'Є',sizediff:2500,comment:'Відкинуто редагування користувача Y'},
 {title:'Ж',sizediff:800,comment:'Додано розділ про скасовано редагування'},{title:'З',sizediff:50,comment:'Reverted edits by Z'}];
console.log(JSON.stringify(contribs.filter(c=>!isRevert(c)).map(c=>c.title)));"""
        f = tmp_path / "t.js"
        f.write_text(code, encoding="utf-8")
        out = subprocess.run(["node", str(f)], capture_output=True, text=True).stdout.strip()
        assert out == '["Б","Г","Ж"]'


class TestPatrolLongRequests:
    def test_mw_uses_post_for_long_queries(self, admin, tmp_path):
        import re, subprocess, shutil
        if not shutil.which("node"):
            return
        c = make_contest(admin)
        html = admin.get(f"/?view=analysis&contest={c['id']}").data.decode("utf-8")
        js = "\n".join(re.findall(r"<script[^>]*>(.*?)</script>", html, re.S))
        m = re.search(r"async function mw\(api,params,tries\)\{.*?\n\}\n", js, re.S)
        assert m
        code = "function sleep(ms){return Promise.resolve()}\nconst calls=[];\n" + m.group(0) + """
globalThis.fetch=async(url,opt)=>{calls.push({url,method:(opt||{}).method||'GET',body:opt&&opt.body?String(opt.body):''});
 return {ok:true,status:200,headers:{get(){return null}},json:async()=>({query:{}})}};
(async()=>{
 await mw('https://x/w/api.php',{action:'query',titles:'А|Б'});
 const long=Array.from({length:50},(_, i)=>'Дуже довга українська назва статті номер '+i).join('|');
 await mw('https://x/w/api.php',{action:'query',prop:'flagged',titles:long});
 console.log(JSON.stringify(calls.map(c=>[c.method,c.url,c.body.indexOf('origin')>=0,c.body.indexOf('titles=')>=0])));
})();"""
        f = tmp_path / "t.js"
        f.write_text(code, encoding="utf-8")
        out = subprocess.run(["node", str(f)], capture_output=True, text=True)
        import json
        res = json.loads(out.stdout.strip())
        assert res[0][0] == "GET" and "titles=" in res[0][1]
        assert res[1] == ["POST", "https://x/w/api.php?origin=*", False, True]

    def test_patrol_reports_error_details(self, admin):
        c = make_contest(admin)
        html = admin.get(f"/?view=analysis&contest={c['id']}").data.decode("utf-8")
        assert "autoErr" in html and "PATROL.autoErr" in html


class TestUnifiedXlsxExtraSheets:
    def test_extra_sheets_present_with_data(self):
        import io
        import openpyxl
        import app as A
        t = A.T["uk"]
        arts = [{"user": "U1", "title": "Стаття А", "created": True, "bytes": 5000, "avg": 8.0, "counted": True,
                 "reason": "", "pts": 4.0, "jurors": "", "comments": "", "url": "https://uk.wikipedia.org/wiki/A",
                 "raw_noms": [], "nom_txt": "Загальна", "nk": "", "src": ""}]
        contest = {"name": "К", "pts_div": 10000}
        extra = {
            "cv": {"U1||Стаття А": {"confidence": 0.8, "url": "https://x.org/a", "scope": "added", "by": "Адмін", "checked": "2026-12-14"}},
            "ai": {"U1||Стаття А": {"level": "signs", "findings": [{"code": "utm", "severity": "strong", "count": 2}],
                                     "links": {"dead": [{"url": "u"}]}, "ids": [], "by": "Адмін", "checked": "2026-12-14"}},
            "tr": {("U1", "Стаття А"): {"uk": {"bytes": 5000}, "en": {"title": "A", "url": "https://en.wikipedia.org/wiki/A", "bytes": 3000},
                                         "ru": None, "translated": True, "src_lang": "en", "confidence": "high",
                                         "evidence": [{"kind": "tag", "detail": "contenttranslation"}],
                                         "first": {"ts": "2026-11-02T10:00:00Z"}}},
        }
        wb = openpyxl.load_workbook(io.BytesIO(A.build_results_xlsx(contest, arts, [], t, extra, "uk")))
        for n in ("Копівіо", "Ознаки ШІ", "Переклади"):
            assert n in wb.sheetnames
        assert wb["Копівіо"]["E2"].value == 80 and wb["Копівіо"]["F2"].value == "ймовірний плагіат"
        assert wb["Ознаки ШІ"]["D2"].value == "є ознаки" and wb["Ознаки ШІ"]["F2"].value == 1
        tr = wb["Переклади"]
        assert tr["E2"].value == 5000 and tr["G2"].value == 3000 and tr["J2"].value == "Так" and tr["K2"].value == "en"
        assert "contenttranslation" in tr["L2"].value

    def test_no_extra_sheets_without_data(self):
        import io
        import openpyxl
        import app as A
        arts = [{"user": "U1", "title": "A", "created": True, "bytes": 5000, "avg": 8.0, "counted": True, "reason": "",
                 "pts": 4.0, "jurors": "", "comments": "", "url": "https://uk.wikipedia.org/wiki/A", "raw_noms": [],
                 "nom_txt": "", "nk": "", "src": ""}]
        wb = openpyxl.load_workbook(io.BytesIO(A.build_results_xlsx({"name": "К"}, arts, [], A.T["uk"])))
        assert "Копівіо" not in wb.sheetnames and "Переклади" not in wb.sheetnames


class TestTalkTab:
    def test_page_has_talk_tab_and_draft(self, admin):
        c = make_contest(admin)
        html = admin.get(f"/?view=analysis&contest={c['id']}").data.decode("utf-8")
        for needle in ("ensureTalk", "talkPane", "draftFor", "copyTalkDraft", "preloadtitle", "section=new",
                       "'talk',T.tab_talk"):
            assert needle in html, needle
        # нічого не надсилається у Вікіпедію з коду: немає запитів на запис
        assert "action:'edit'" not in html

    def test_draft_text_in_node(self, admin, tmp_path):
        import re, subprocess, shutil
        if not shutil.which("node"):
            return
        c = make_contest(admin)
        html = admin.get(f"/?view=analysis&contest={c['id']}").data.decode("utf-8")
        js = "\n".join(re.findall(r"<script[^>]*>(.*?)</script>", html, re.S))
        a, b = js.index("const TT={"), js.index("async function ensureTalk")
        code = ("const AISIGNS={'U||A':{links:{dead:[{url:'http://x.ua/a',reason:'404'}]},ids:[{kind:'ISBN',value:'1'}],findings:[]}};"
                "const COPYVIO={'U||A':{confidence:0.8,url:'https://s.org/x'}};const CONTEST={name:'К'};\n"
                + js[a:b] + "\nconst r=draftFor({host:'uk.wikipedia.org',user:'U',title:'A'});console.log(JSON.stringify(r));")
        f = tmp_path / "d.js"
        f.write_text(code, encoding="utf-8")
        import json
        out = json.loads(subprocess.run(["node", str(f)], capture_output=True, text=True).stdout)
        t = out["text"]
        assert "[[Користувач:U|U]]" in t and "http://x.ua/a (404)" in t and "ISBN 1" in t and "80%" in t
        assert t.rstrip().endswith("~~~~")
