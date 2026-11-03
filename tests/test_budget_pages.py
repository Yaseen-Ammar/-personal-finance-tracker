import re
from datetime import date
from decimal import Decimal

import pytest

from app.extensions import db
from app.models import Budget, FlowType
from app.services.budget_service import create_budget
from app.services.category_service import create_category
from app.services.periods import Month

from .conftest import PASSWORD, add_account, add_txn, category_of

D = Decimal
JUNE = Month(date(2026, 6, 1))
Q = "?year=2026&month=6"


def get(client, path="/budgets/", query=Q):
    r = client.get(path + query)
    assert r.status_code == 200, r.status_code
    return r.get_data(as_text=True)


def mk(user, cat, amount, month=JUNE):
    return create_budget(user.id, month, category_of(user, cat).id, D(amount))


def budgets_in_db(user):
    db.session.expire_all()
    return {b.category.name: b.amount for b in db.session.query(Budget).filter_by(user_id=user.id)}


@pytest.fixture
def acct(seeded_user):
    return add_account(seeded_user, "Checking", opening="5000.00")


# ---- List page ----------------------------------------------------------------------------------
def test_empty_state_explains_budgets_and_offers_to_create_one(alice_client):
    html = get(alice_client)
    assert "No budgets for June 2026" in html and "Create your first budget" in html
    assert 'role="progressbar"' not in html and "Copy budgets from" not in html


def test_empty_state_suggests_where_money_is_going(alice_client, seeded_user, acct):
    add_txn(seeded_user, acct, "Dining Out", "50.00", on=date(2026, 6, 3))
    html = " ".join(get(alice_client).split())            # the template wraps this sentence over two lines
    assert "You've spent $50.00 this month, mostly on Dining Out" in html


def test_budget_list_shows_progress_status_and_orders_by_risk(alice_client, seeded_user, acct):
    mk(seeded_user, "Health", "100")        # 10 spent  -> OK
    mk(seeded_user, "Groceries", "100")     # 130       -> over
    mk(seeded_user, "Transport", "100")     # 85        -> close
    for cat, amount in (("Health", "10.00"), ("Groceries", "130.00"), ("Transport", "85.00")):
        add_txn(seeded_user, acct, cat, amount, on=date(2026, 6, 10))
    html = get(alice_client)
    rows = html.split('id="bud-list-title"')[1]
    assert rows.index("Groceries") < rows.index("Transport") < rows.index("Health")
    assert "Over by $30.00" in rows and "Close to limit · $15.00 left" in rows and "$90.00 left" in rows
    assert "$130.00" in rows and "of $100.00" in rows and "130.0% used" in rows
    assert html.count('role="progressbar"') == 3


def test_progress_bars_are_accessible_and_capped(alice_client, seeded_user, acct):
    mk(seeded_user, "Groceries", "100")
    add_txn(seeded_user, acct, "Groceries", "132.50", on=date(2026, 6, 10))
    html = get(alice_client)
    bar = re.search(r'<div class="progress budget-progress"[^>]*>', html).group(0)
    assert 'aria-label="Groceries budget used"' in bar
    assert 'aria-valuenow="100"' in bar and 'aria-valuemin="0"' in bar and 'aria-valuemax="100"' in bar
    assert "132.5% used, over budget by $32.50" in bar                                # the honest figure is still announced
    assert 'class="progress-bar budget-over" style="width: 100%"' in html            # ...but the bar is capped at full width


def test_summary_cards(alice_client, seeded_user, acct):
    mk(seeded_user, "Groceries", "200"); mk(seeded_user, "Transport", "100")
    add_txn(seeded_user, acct, "Groceries", "250.00", on=date(2026, 6, 4))
    add_txn(seeded_user, acct, "Transport", "20.00", on=date(2026, 6, 5))
    html = get(alice_client)
    assert "$300.00" in html            # budgeted
    assert "$270.00" in html            # spent
    assert "90.0% of your budgets" in html
    assert "$30.00" in html and "Remaining" in html
    assert "1 over, 0 close to limit" in html


def test_overall_over_budget_is_labelled_not_shown_as_a_negative(alice_client, seeded_user, acct):
    mk(seeded_user, "Groceries", "50")
    add_txn(seeded_user, acct, "Groceries", "80.00", on=date(2026, 6, 4))
    html = get(alice_client)
    assert "Over budget by" in html and "-$30.00" not in html


def test_unbudgeted_spending_links_to_a_prefilled_form(alice_client, seeded_user, acct):
    mk(seeded_user, "Groceries", "100")
    add_txn(seeded_user, acct, "Shopping", "60.00", on=date(2026, 6, 4))
    html = get(alice_client)
    section = html.split('id="unbud-title"')[1]
    assert "Spending without a budget · $60.00" in html and "Shopping" in section
    assert f"category={category_of(seeded_user, 'Shopping').id}" in section


def test_month_selection_and_invalid_months(alice_client, seeded_user, acct):
    mk(seeded_user, "Groceries", "100", month=JUNE)
    mk(seeded_user, "Transport", "50", month=JUNE.shift(1))
    june = get(alice_client).split('id="bud-list-title"')[1]
    assert "Groceries" in june and "Transport" not in june
    july = get(alice_client, query="?year=2026&month=7")
    assert "July 2026" in july and "Transport" in july.split('id="bud-list-title"')[1]
    for bad in ("?year=2026&month=13", "?year=abc&month=1", "?month=3", "?year=%C2%B2&month=5"):
        html = get(alice_client, query=bad)
        assert "isn&#39;t valid, so the current month is shown" in html


# ---- Creating --------------------------------------------------------------------------------------
def create(client, category_id, amount, query=Q):
    return client.post("/budgets/new" + query, data={"category_id": category_id, "amount": amount})


def test_create_budget_through_the_form(alice_client, seeded_user):
    cat = category_of(seeded_user, "Groceries")
    r = create(alice_client, cat.id, "400.50")
    assert r.status_code == 302 and "year=2026" in r.headers["Location"] and "month=6" in r.headers["Location"]
    assert budgets_in_db(seeded_user) == {"Groceries": D("400.50")}
    assert "Budget created" in get(alice_client)


def test_new_form_lists_only_available_expense_categories(alice_client, seeded_user, seeded_other):
    mk(seeded_user, "Groceries", "100")
    create_category(seeded_user.id, "AliceOnlyCat", FlowType.EXPENSE)
    create_category(seeded_other.id, "BobOnlyCat", FlowType.EXPENSE)
    html = get(alice_client, "/budgets/new")
    select = re.search(r'<select[^>]*id="category_id".*?</select>', html, re.S).group(0)
    assert "Transport" in select and "AliceOnlyCat" in select
    assert "Groceries" not in select       # already budgeted this month
    assert "Salary" not in select          # income
    assert "BobOnlyCat" not in select      # someone else's
    assert "For June 2026" in html and "$" in html


def test_new_form_preselects_the_requested_category(alice_client, seeded_user):
    cat = category_of(seeded_user, "Transport")
    html = get(alice_client, "/budgets/new", query=f"{Q}&category={cat.id}")
    assert re.search(rf'<option[^>]*selected[^>]*value="{cat.id}"|<option[^>]*value="{cat.id}"[^>]*selected', html)


@pytest.mark.parametrize("amount", ["0", "-5", "abc", "NaN", "Infinity", "1.234", "1e20", "1000000000000", ""])
def test_invalid_amounts_create_nothing(alice_client, seeded_user, amount):
    r = create(alice_client, category_of(seeded_user, "Groceries").id, amount)
    assert r.status_code == 200 and budgets_in_db(seeded_user) == {}


def test_cannot_create_for_income_foreign_or_already_budgeted_categories(alice_client, seeded_user, seeded_other):
    mk(seeded_user, "Groceries", "100")
    for cid in (category_of(seeded_user, "Salary").id, category_of(seeded_other, "Groceries").id,
                category_of(seeded_user, "Groceries").id, 999999, "abc"):
        r = create(alice_client, cid, "10")
        errors = re.findall(r'invalid-feedback"[^>]*>(.*?)</div>', r.get_data(as_text=True), re.S)
        assert r.status_code == 200 and errors, f"{cid!r} should be refused with a visible error"
    assert budgets_in_db(seeded_user) == {"Groceries": D("100.00")}
    assert budgets_in_db(seeded_other) == {}


def test_all_categories_budgeted_redirects_with_a_message(alice_client, seeded_user):
    from app.services.budget_service import available_categories
    for c in available_categories(seeded_user.id, JUNE):
        create_budget(seeded_user.id, JUNE, c.id, D("1"))
    r = alice_client.get("/budgets/new" + Q)
    assert r.status_code == 302 and "/budgets/" in r.headers["Location"]
    followed = alice_client.get("/budgets/new" + Q, follow_redirects=True).get_data(as_text=True)
    assert "Every expense category already has a budget for June 2026" in followed


# ---- Editing & deleting --------------------------------------------------------------------------------
def test_edit_prefills_and_updates_the_limit(alice_client, seeded_user):
    b = mk(seeded_user, "Groceries", "100")
    html = alice_client.get(f"/budgets/{b.id}/edit").get_data(as_text=True)
    assert "Groceries · June 2026" in html and 'value="100.00"' in html and "category_id" not in html
    r = alice_client.post(f"/budgets/{b.id}/edit", data={"amount": "250"})
    assert r.status_code == 302 and "month=6" in r.headers["Location"]
    assert budgets_in_db(seeded_user) == {"Groceries": D("250.00")}


@pytest.mark.parametrize("amount", ["0", "-1", "abc", "1.005", ""])
def test_edit_rejects_bad_amounts(alice_client, seeded_user, amount):
    b = mk(seeded_user, "Groceries", "100")
    assert alice_client.post(f"/budgets/{b.id}/edit", data={"amount": amount}).status_code == 200
    assert budgets_in_db(seeded_user) == {"Groceries": D("100.00")}


def test_delete_needs_post_and_keeps_transactions(alice_client, seeded_user, acct):
    b = mk(seeded_user, "Groceries", "100")
    add_txn(seeded_user, acct, "Groceries", "10.00", on=date(2026, 6, 4))
    assert alice_client.get(f"/budgets/{b.id}/delete").status_code == 405
    r = alice_client.post(f"/budgets/{b.id}/delete")
    assert r.status_code == 302 and "month=6" in r.headers["Location"]
    assert budgets_in_db(seeded_user) == {}
    from app.models import Transaction
    assert db.session.query(Transaction).count() == 1


def test_delete_dialog_is_rendered_with_context(alice_client, seeded_user):
    mk(seeded_user, "Groceries", "100")
    html = get(alice_client)
    assert 'data-confirm-title="Delete budget?"' in html and "Your transactions are not affected" in html
    assert "Edit<span class=\"visually-hidden\"> Groceries budget</span>" in html


# ---- Copy previous month --------------------------------------------------------------------------------------
def test_copy_button_only_appears_when_there_is_something_to_copy(alice_client, seeded_user):
    assert "Copy budgets from" not in get(alice_client)
    mk(seeded_user, "Groceries", "100", month=JUNE.shift(-1))
    mk(seeded_user, "Transport", "50", month=JUNE.shift(-1))
    assert "Copy budgets from May 2026" in get(alice_client)
    mk(seeded_user, "Groceries", "120")                                   # one already set for June: one left to copy
    assert "Copy budgets from May 2026" in get(alice_client)
    mk(seeded_user, "Transport", "60")                                    # nothing left to copy
    assert "Copy budgets from" not in get(alice_client)


def test_empty_state_wording_depends_on_whether_other_months_have_budgets(alice_client, seeded_user):
    assert "Create your first budget" in get(alice_client)
    mk(seeded_user, "Groceries", "100", month=JUNE.shift(-1))
    html = get(alice_client)
    assert "Create a budget" in html and "Create your first budget" not in html


def test_copy_button_disappears_once_everything_is_copied(alice_client, seeded_user):
    mk(seeded_user, "Groceries", "100", month=JUNE.shift(-1))
    alice_client.post("/budgets/copy" + Q)
    assert "Copy budgets from" not in get(alice_client)


def test_copy_creates_budgets_and_reports_what_happened(alice_client, seeded_user):
    mk(seeded_user, "Groceries", "100", month=JUNE.shift(-1))
    mk(seeded_user, "Transport", "60", month=JUNE.shift(-1))
    r = alice_client.post("/budgets/copy" + Q, follow_redirects=True)
    assert "Copied 2 budgets from May 2026" in r.get_data(as_text=True)
    assert db.session.query(Budget).filter_by(user_id=seeded_user.id, month=date(2026, 6, 1)).count() == 2
    again = alice_client.post("/budgets/copy" + Q, follow_redirects=True).get_data(as_text=True)
    assert "Nothing to copy" in again
    assert db.session.query(Budget).filter_by(user_id=seeded_user.id).count() == 4   # 2 in May + 2 in June, no extras


def test_copy_with_nothing_to_copy_is_a_warning_not_an_error(alice_client):
    r = alice_client.post("/budgets/copy" + Q, follow_redirects=True)
    assert r.status_code == 200 and "no budgets in May 2026" in r.get_data(as_text=True)


# ---- Isolation & security --------------------------------------------------------------------------------------------
def test_bob_sees_none_of_alices_budgets(bob_client, seeded_user, seeded_other, acct):
    create_category(seeded_user.id, "AliceSecretCat", FlowType.EXPENSE)
    cid = category_of(seeded_user, "AliceSecretCat").id
    create_budget(seeded_user.id, JUNE, cid, D("7777.77"))
    mk(seeded_other, "Transport", "5")
    html = get(bob_client)
    assert "AliceSecretCat" not in html and "7,777.77" not in html and "Transport" in html


@pytest.mark.parametrize("method, path", [("GET", "/budgets/{id}/edit"), ("POST", "/budgets/{id}/edit"), ("POST", "/budgets/{id}/delete")])
def test_other_users_budget_is_a_404(bob_client, seeded_user, method, path):
    b = mk(seeded_user, "Groceries", "100")
    assert bob_client.open(path.format(id=b.id), method=method, data={"amount": "1"}).status_code == 404
    assert budgets_in_db(seeded_user) == {"Groceries": D("100.00")}


def test_bob_cannot_copy_or_see_alices_previous_month(bob_client, seeded_user, seeded_other):
    mk(seeded_user, "Groceries", "100", month=JUNE.shift(-1))
    assert "Copy budgets from" not in get(bob_client)
    bob_client.post("/budgets/copy" + Q)
    assert budgets_in_db(seeded_other) == {}


@pytest.mark.parametrize("path", ["/budgets/new?year=2026&month=6", "/budgets/{id}/edit", "/budgets/{id}/delete", "/budgets/copy?year=2026&month=6"])
def test_post_without_csrf_token_is_rejected(app, seeded_user, path):
    b = mk(seeded_user, "Groceries", "100", month=JUNE.shift(-1))
    client = app.test_client()
    app.config["WTF_CSRF_ENABLED"] = False
    client.post("/auth/login", data={"email": "alice@example.com", "password": PASSWORD})
    app.config["WTF_CSRF_ENABLED"] = True
    assert client.post(path.format(id=b.id), data={"category_id": 1, "amount": "5"}).status_code == 400
    assert len(budgets_in_db(seeded_user)) == 1


def test_hostile_category_names_are_escaped(alice_client, seeded_user, acct):
    evil = "<img src=x onerror=alert(1)>"
    cat = create_category(seeded_user.id, evil, FlowType.EXPENSE)
    create_budget(seeded_user.id, JUNE, cat.id, D("10"))
    html = get(alice_client)
    assert evil not in html and "&lt;img src=x onerror=alert(1)&gt;" in html


def test_money_follows_the_configured_currency(app, alice_client, seeded_user, acct):
    mk(seeded_user, "Groceries", "100")
    add_txn(seeded_user, acct, "Groceries", "40.00", on=date(2026, 6, 4))
    app.config.update(CURRENCY_CODE="GBP", CURRENCY_LOCALE="en_GB")
    html = get(alice_client)
    assert "£40.00" in html and "£100.00" in html and "£60.00 left" in html and "$" not in re.sub(r"<script.*?</script>", "", html, flags=re.S)


# ---- Dashboard card -------------------------------------------------------------------------------------------------------
def test_dashboard_shows_budgets_most_at_risk_first(alice_client, seeded_user, acct):
    for cat, limit, spent in (("Health", "100", "10"), ("Groceries", "100", "140"), ("Transport", "100", "85")):
        mk(seeded_user, cat, limit)
        add_txn(seeded_user, acct, cat, spent, on=date(2026, 6, 6))
    html = get(alice_client, "/dashboard")
    card = html.split('id="bud-title"')[1].split("</section>")[0]
    assert "Budgets · Jun 2026" in html and card.index("Groceries") < card.index("Transport") < card.index("Health")
    assert "1 over budget" in card and "3 budgets this month" in card and "Over by $40.00" in card


def test_dashboard_limits_the_card_to_four_and_links_to_the_rest(alice_client, seeded_user, acct):
    for cat in ("Groceries", "Transport", "Health", "Utilities", "Shopping"):
        mk(seeded_user, cat, "100")
    add_txn(seeded_user, acct, "Groceries", "1.00", on=date(2026, 6, 6))
    card = get(alice_client, "/dashboard").split('id="bud-title"')[1].split("</section>")[0]
    assert card.count("budget-row") == 4 and "see all" in card and "5 budgets this month" in card


def test_dashboard_nudges_when_there_are_no_budgets(alice_client, seeded_user, acct):
    add_txn(seeded_user, acct, "Groceries", "1.00", on=date(2026, 6, 6))
    card = get(alice_client, "/dashboard").split('id="bud-title"')[1].split("</section>")[0]
    assert "No budgets for June 2026" in card and "Create a budget" in card


def test_new_users_dashboard_has_no_budget_card(alice_client):
    assert 'id="bud-title"' not in get(alice_client, "/dashboard")


def test_budgets_in_the_sidebar(alice_client):
    html = get(alice_client)
    assert 'href="/budgets/"' in html and re.search(r'class="nav-link active"[^>]*aria-current="page"[^>]*href="/budgets/"', html)
