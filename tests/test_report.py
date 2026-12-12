"""Tests of report.py: the /cacheguard report page."""
import os
import re
import time
from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from conftest import _gap_rows, observation


@pytest.fixture(autouse=True)
def _show_small_tables(env):
    env.plugin._MIN_TABLE_CALLS = 0  # these tests use a handful of rows


def _page(env, rows):
    env.plugin._load_observations = lambda: rows
    return env.plugin._page(rows)


DAY = 86400


def _at(day=0, hour=12):
    """A timestamp at `hour` local time, `day` days from today (0 = today)."""
    midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    return (midnight + timedelta(days=day, hours=hour)).timestamp()


def _today():
    return datetime.now().date()


def _day(day):
    return day.strftime("%b %d")


def _loss(model, ts, tokens, cause=None, **extra):
    """A call that lost `tokens` of a cached prompt (a pause, or a context change with `cause`)."""
    if cause:
        return observation(model=model, ts=ts, gap=20, prompt=tokens, read=0, expected=None, cause=cause) | extra
    return observation(model=model, ts=ts, gap=400, prompt=tokens, read=0, expected=tokens) | extra


def _warmup(model="p/m", day=-10):
    """Three earlier reads: a later zero read is then judged."""
    return [observation(model=model, ts=_at(day, 1 + i), gap=0) for i in range(3)]


def _price(env, monkeypatch, prices, seen=None):
    def fake(provider, model):
        if seen is not None:
            seen.append((provider, model))
        return prices
    monkeypatch.setattr(env.plugin, "_list_prices", fake)


# ---- the page ---------------------------------------------------------------
def test_page_of_an_empty_journal_says_so_and_has_no_chart(env):
    page = _page(env, [])
    assert "No calls recorded yet" in page and 'role="img"' not in page and "<table" not in page


def test_page_works_offline_with_one_inline_script(env):
    page = _page(env, _warmup() + [_loss("p/m", _at(0, 10), 1000)])
    for banned in ("<script src", "http://", "https://", "<link", "@import", "fetch("):
        assert banned not in page
    assert page.count("<script>") == 1 and "localStorage" in page
    assert "prefers-color-scheme" in page and page.startswith("<!doctype html>")
    assert "Nothing in this page leaves your machine" in page
    assert "check them before you share the page" in page


def test_page_times_are_local_with_the_zone_name(env, monkeypatch):
    was = os.environ.get("TZ")
    monkeypatch.setenv("TZ", "Europe/Paris")
    time.tzset()
    try:
        stamp = _at(0, 10)
        assert env.plugin._when(stamp) == datetime.fromtimestamp(stamp).strftime("%b %d %H:%M")
        page = _page(env, _warmup() + [_loss("p/m", stamp, 1000)])
        assert f"Times in {datetime.now().astimezone().tzname()}" in page
    finally:
        if was is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = was
        time.tzset()


def test_cards_give_the_summary_of_the_last_seven_days(env, monkeypatch):
    _price(env, monkeypatch, (Decimal("2"), Decimal("0"), None))  # $2 per million tokens rebilled
    rows = _warmup(day=-15)
    rows.append(_loss("p/m", _at(-8, 11), 1_000_000))  # the 7 days before: $2
    rows += [_loss("p/m", _at(0, 10), 2_000_000), _loss("p/m", _at(0, 11), 1_000_000)]  # $6
    env.plugin._record_usage("p/m", 10_000_000, _at(0, 9))  # 20M sent in the last 7 days
    env.plugin._record_usage("p/m", 10_000_000, _at(0, 12))
    env.plugin._record_usage("p/m", 4_000_000, _at(-8, 9))  # 4M sent the 7 days before
    page = _page(env, rows)
    assert '<span>Lost, last 7 days</span><b class="api">$6.00</b>' in page
    assert '<b class="paid">$6.00</b>' in page and '<b class="tok">3.0M</b>' in page
    assert "+200% vs the 7 days before" in page
    assert "<b>15.00%</b>" in page and "-40% vs the 7 days before" in page
    assert "<b>2</b><span>of 2 Hermes calls</span>" in page
    # the losses themselves are in the charts and the table, under the same figure
    assert page.count("$6.00") >= 4


def test_the_three_costliest_causes_come_first(env, monkeypatch):
    _price(env, monkeypatch, (Decimal("2"), Decimal("0"), None))
    rows = _warmup()
    rows += [_loss("p/m", _at(0, 10), 500_000),  # $1, not in the top 3
             _loss("p/m", _at(0, 11), 2_000_000, cause="rewrite", part="reasoning"),  # $4
             _loss("p/m", _at(0, 12), 1_500_000, cause="rewrite", part="system"),  # $3
             _loss("p/m", _at(0, 13), 1_000_000, cause="rewrite", part="tools")]  # $2
    fixes = _page(env, rows).split("<h2>What cost you most")[1].split("<h2>")[0]
    order = [fixes.index(name) for name in ("reasoning changed", "system changed", "tools changed")]
    assert order == sorted(order) and "pause" not in fixes
    assert "reasoning changed" in fixes and "$4.00" in fixes
    assert "1 time," in fixes and "1 times," not in fixes  # each cause has one call


def test_a_one_day_journal_has_no_daily_or_weekly_chart_and_says_since(env, monkeypatch):
    _price(env, monkeypatch, (Decimal("2"), Decimal("0"), None))
    rows = [observation(ts=_at(0, 1 + i), gap=0) for i in range(3)]
    rows += [_loss("p/m", _at(0, 10), 1_000_000), _loss("p/m", _at(0, 11), 2_000_000)]
    page = _page(env, rows)
    assert f"Lost, since {_day(_today())}" in page
    assert f"<h2>Every call, since {_day(_today())}</h2>" in page
    assert f"What cost you most, since {_day(_today())}" in page
    assert "Every day, by model" not in page and "Week by week" not in page
    assert "last 7 days" not in page and "last 30 days" not in page


def test_old_rows_stay_out_of_the_page(env, monkeypatch):
    _price(env, monkeypatch, (Decimal("2"), Decimal("0"), None))
    rows = _warmup(day=-45)
    rows.append(_loss("p/old", _at(-40, 11), 9_000_000))
    rows += _warmup(day=-3) + [_loss("p/m", _at(0, 10), 1_000_000)]
    page = _page(env, rows)
    assert "p/old" not in page and "$18.00" not in page
    assert "$2.00" in page


def test_page_escapes_model_names_and_titles(env, monkeypatch):
    _price(env, monkeypatch, (Decimal("2"), Decimal("0"), None))
    con = env.db()
    con.execute("create table if not exists sessions (id text, title text)")
    con.execute("insert into sessions values (?, ?)", ("local-<b>x</b>", "<b>chat</b>"))
    con.commit()
    con.close()
    rows = _warmup(model="p/<b>x</b>") + [_loss("p/<b>x</b>", _at(0, 10), 1000, session="local-<b>x</b>")]
    page = _page(env, rows)
    assert "<b>x</b>" not in page and "&lt;b&gt;x&lt;/b&gt;" in page
    assert "<b>chat</b>" not in page and "&lt;b&gt;chat&lt;/b&gt;" in page


# ---- the Simple view --------------------------------------------------------
def _simple(page):
    """The Simple view's part of the page."""
    return page.split('<div class="simple">')[1].split('<div class="detailed">')[0]


def _loss_rows(page, key="7d"):
    """The first column of the Simple table of one window: the models in the order shown."""
    table = _simple(page).split(f'class="per-{key}"')[1].split('<table class="losses">')[1].split("</table>")[0]
    return re.findall(r'<td class="m">([^<]+)</td>', table)


def test_the_page_opens_on_the_simple_view_under_a_bar(env, monkeypatch):
    _price(env, monkeypatch, (Decimal("2"), Decimal("0"), None))
    page = _page(env, _warmup(day=-15) + [_loss("p/m", _at(0, 10), 1_000_000)])
    assert "<title>cacheguard report</title>" in page
    assert '<div class="name">cacheguard<span>report</span></div>' in page
    assert "Prompt cache losses · " in page
    assert "<h1" not in page and "Prompt cache report" not in page
    assert '<div class="switch"><div class="bar">' in page and page.count('class="switch"') == 1
    for name in ("View", "Last", "Show"):
        assert f"<em>{name}</em>" in page
    assert '<input type="radio" class="view" name="view" id="v-simple" checked>' in page
    assert '<input type="radio" class="period" name="period" id="p-24h" checked>' in page
    for key in ("24h", "3d", "7d"):
        assert _simple(page).count(f'class="per-{key}"') == 1


def test_the_simple_view_adds_up_the_three_rolling_windows(env, monkeypatch):
    _price(env, monkeypatch, (Decimal("2"), Decimal("0"), None))
    rows = _warmup(day=-15) + [_loss("p/m", _at(0, 10), 1_000_000),  # $2 today
                               _loss("p/m", _at(-2, 10), 1_000_000)]  # $2, two days ago
    simple = _simple(_page(env, rows))
    for words in ("Lost in the last 24 hours", "Lost in the last 3 days", "Lost in the last 7 days"):
        assert words in simple
    assert '<p class="big"><span class="api">$2.00</span>' in simple.split('class="per-24h"')[1].split("<ul")[0]
    assert '<p class="big"><span class="api">$4.00</span>' in simple.split('class="per-3d"')[1].split("<ul")[0]
    assert '<p class="big"><span class="api">$4.00</span>' in simple.split('class="per-7d"')[1].split("<ul")[0]


def test_a_young_journal_shows_no_comparison_in_either_view(env, monkeypatch):
    _price(env, monkeypatch, (Decimal("2"), Decimal("0"), None))
    rows = [observation(ts=_at(0, 1 + i), gap=0) for i in range(3)] + [_loss("p/m", _at(0, 10), 1_000_000)]
    page = _page(env, rows)
    assert "before:" not in page and "vs the 7 days before" not in page
    assert "Lost since " in _simple(page) and "No message lost the cache" not in _simple(page)


def test_an_eight_day_journal_compares_what_it_covers_only(env, monkeypatch):
    _price(env, monkeypatch, (Decimal("2"), Decimal("0"), None))
    page = _page(env, _warmup(day=-8) + [_loss("p/m", _at(0, 10), 1_000_000)])
    simple = _simple(page)
    assert "the 24 hours before:" in simple and "the 3 days before:" in simple
    assert "the 7 days before" not in simple  # 8 days is not 14: the window before is not covered
    assert "vs the 7 days before" not in page  # neither do the Detailed cards


def test_a_fortnight_of_journal_shows_the_7_day_comparison(env, monkeypatch):
    _price(env, monkeypatch, (Decimal("2"), Decimal("0"), None))
    rows = _warmup(day=-15) + [_loss("p/m", _at(-8, 10), 1_000_000), _loss("p/m", _at(0, 10), 2_000_000)]
    page = _page(env, rows)
    assert "the 7 days before: $2.00" in _simple(page)
    assert "vs the 7 days before" in page  # the Detailed cards


def test_an_earlier_amount_under_the_floor_shows_no_percentage(env, monkeypatch):
    _price(env, monkeypatch, (Decimal("2"), Decimal("0"), None))  # $2 per million tokens
    rows = _warmup(day=-15) + [_loss("p/m", _at(-8, 10), 20_000),  # $0.04: under $0.10
                               _loss("p/m", _at(0, 10), 1_000_000)]
    simple = _simple(_page(env, rows))
    assert "the 7 days before: $0.04</span>" in simple  # the amount, no percentage after it
    assert "$0.04 (<span" not in simple


def test_three_causes_then_the_rest_fold(env, monkeypatch):
    _price(env, monkeypatch, (Decimal("2"), Decimal("0"), None))
    rows = _warmup(day=-15)
    for i, part in enumerate(("reasoning", "system", "tools", "messages", "context")):
        rows.append(_loss("p/m", _at(0, 10 + i), 500_000 - i * 50_000, cause="rewrite", part=part))
    week = _simple(_page(env, rows)).split('class="per-7d"')[1]
    assert week.count('class="advice"') == 5  # one for every cause, folded or not
    assert '<details><summary>2 more causes</summary>' in week
    top = week.split("</ul>")[0]
    for name in ("reasoning changed", "system changed", "tools changed"):
        assert name in top
    assert "messages changed" not in top and "context changed" not in top


def test_the_loss_table_is_capped_at_fifteen_costliest_first(env, monkeypatch):
    _price(env, monkeypatch, (Decimal("2"), Decimal("0"), None))
    rows = []
    for n in range(17):
        rows += _warmup(f"p/m{n}", day=-2) + [_loss(f"p/m{n}", _at(0, 10) + n, (n + 1) * 10_000)]
    page = _page(env, rows)
    models = _loss_rows(page)
    assert len(models) == 15 and models[0] == "m16" and models[-1] == "m2"
    assert "and 2 more losses not listed here." in page


def test_a_loss_with_no_known_price_comes_last_in_the_table(env, monkeypatch):
    def fake(provider, model):
        return None if model == "free" else (Decimal("2"), Decimal("0"), None)
    monkeypatch.setattr(env.plugin, "_list_prices", fake)
    rows = _warmup("p/m", day=-2) + _warmup("p/free", day=-2)
    rows += [_loss("p/m", _at(0, 10), 3_000_000), _loss("p/free", _at(0, 11), 9_000_000)]
    assert _loss_rows(_page(env, rows)) == ["m", "free"]


def test_the_simple_table_shows_the_day_when_it_is_not_today(env, monkeypatch):
    _price(env, monkeypatch, (Decimal("2"), Decimal("0"), None))
    rows = _warmup(day=-3) + [_loss("p/m", _at(-2, 9), 1_000_000), _loss("p/m", _at(0, 10), 100_000)]
    week = _simple(_page(env, rows)).split('class="per-7d"')[1]
    table = week.split('<table class="losses">')[1]
    assert f'<td class="t">{_day(_today() - timedelta(days=2))}, 09:00</td>' in table
    assert '<td class="t">10:00</td>' in table


def test_the_script_remembers_the_view_and_the_period(env):
    page = _page(env, [])
    assert "input.view,input.period{display:none}" in page
    for name in ("'view'", "'period'"):
        assert name in page
    assert '#v-simple:checked~.page .detailed' in page


# ---- prices -----------------------------------------------------------------
def test_price_shown_for_a_priced_model(env, monkeypatch):
    seen = []
    _price(env, monkeypatch, (Decimal("3"), Decimal("0.3"), Decimal("3.75")), seen)
    page = _page(env, _warmup("p/vendor/x") + [_loss("p/vendor/x", _at(0, 10), 200)])
    assert seen == [("p", "vendor/x")]  # looked up once for the whole page
    assert "&lt; $0.01" in page and "Dollars: today's list prices, an estimate" in page


def test_a_cache_write_uses_the_write_rate(env, monkeypatch):
    _price(env, monkeypatch, (Decimal("1000000"), Decimal("0"), Decimal("2000000")))
    row = _loss("p/m", _at(0, 10), 100, cache_write_tokens=5)
    assert '<b class="api">$200.00</b>' in _page(env, _warmup() + [row])  # 100 tokens x $2/M (write rate)
    assert '<b class="api">$100.00</b>' in _page(env, _warmup() + [_loss("p/m", _at(0, 10), 100)])


def test_included_route_and_unknown_model_show_tokens_only(env, monkeypatch):
    for prices in (None, (None, None, None), (Decimal("3"), None, None)):
        _price(env, monkeypatch, prices)
        page = _page(env, _warmup() + [_loss("p/m", _at(0, 10), 2_000_000)])
        assert "$" not in page and "2.0M" in page and "<table" in page


def test_a_pricing_error_still_writes_the_page(env, monkeypatch):
    def boom(provider, model):
        raise RuntimeError("no network")
    monkeypatch.setattr(env.plugin, "_list_prices", boom)
    env.plugin._load_observations = lambda: _warmup() + [_loss("p/m", _at(0, 10), 1000)]
    assert env.plugin._cmd_show("report").startswith("cacheguard: report written to ")
    assert "$" not in (env.home / "cacheguard" / "report.html").read_text(encoding="utf-8")


def test_an_unhealthy_pricing_api_shows_tokens_only(env, monkeypatch):
    _price(env, monkeypatch, (Decimal("2"), Decimal("0"), None))
    env.plugin._H["checks"]["pricing_api"] = (False, "missing")
    assert "$" not in _page(env, _warmup() + [_loss("p/m", _at(0, 10), 1000)])


# ---- the units: paid, API price, tokens -------------------------------------
def _lost_card(page, unit):
    """The figure of the "Lost, last 7 days" card in one unit."""
    card = page.split("<span>Lost, last 7 days</span>")[1].split("</div>")[0]
    return re.findall(rf'<b class="{unit}">([^<]+)</b>', card)[0]


def _dollars(text):
    return float(text.strip("$"))


def test_the_paid_total_plus_the_subscriptions_api_value_is_the_api_total(env, monkeypatch):
    _price(env, monkeypatch, (Decimal("2"), Decimal("0"), None))  # $2 per million tokens
    rows = _warmup("p/m", day=-20) + _warmup("anthropic/claude-x", day=-20)
    rows += [_loss("p/m", _at(0, 10), 2_000_000),  # $4, money paid
             _loss("anthropic/claude-x", _at(0, 11), 1_000_000)]  # $2 at API price: a subscription
    page = _page(env, rows)
    api, paid = _lost_card(page, "api"), _lost_card(page, "paid")
    assert (api, paid, _lost_card(page, "tok")) == ("$6.00", "$4.00", "3.0M")
    assert _dollars(api) == _dollars(paid) + 2.0  # the subscription's API value, never money paid
    # one switch for the whole page, CSS only, on API price by default
    assert '<input type="radio" class="mode" name="unit" id="m-api" checked>' in page
    for label in ("$ at API price, subscriptions included", "$ paid only", "Tokens"):
        assert f">{label}</label>" in page
    assert page.count('type="radio" class="mode"') == 3
    # a row that is zero in the unit shown is hidden in that unit
    assert 'class="z-paid"' in page


def test_an_anthropic_row_is_never_in_the_paid_total(env, monkeypatch):
    _price(env, monkeypatch, (Decimal("2"), Decimal("0"), None))
    rows = _warmup("anthropic/claude-x") + [_loss("anthropic/claude-x", _at(0, 10), 1_000_000)]
    page = _page(env, rows)
    assert _lost_card(page, "api") == "$2.00" and _lost_card(page, "paid") == "$0"
    tables = page.split("Costliest losses, last 7 days")[1]
    api_table = tables.split("</table>")[0]
    assert 'claude-x</td>' in api_table and "subscription</span>" in api_table
    assert "claude-x" not in tables.split('<div class="paid">')[1].split("</div>")[0]
    assert "Anthropic account is a subscription" in page  # the page says its assumption


def test_a_model_with_no_known_price_counts_in_tokens_only(env, monkeypatch):
    def fake(provider, model):
        return (Decimal("2"), Decimal("0"), None) if model == "m" else None
    monkeypatch.setattr(env.plugin, "_list_prices", fake)
    rows = _warmup("p/m") + _warmup("p/noprice")
    rows += [_loss("p/m", _at(0, 10), 1_000_000), _loss("p/noprice", _at(0, 11), 3_000_000)]
    page = _page(env, rows)
    assert _lost_card(page, "api") == "$2.00" and _lost_card(page, "tok") == "4.0M"
    assert "1 loss on models with no known price: tokens only." in page
    tables = page.split("Costliest losses, last 7 days")[1]
    assert "noprice" not in tables.split("</table>")[0]  # no price: left out of the dollar table
    assert "3.0M</td></tr>" in tables.split('<div class="tok">')[1]


# ---- chats, charts, tables --------------------------------------------------
def test_costliest_losses_show_the_chat_title_and_short_id(env, monkeypatch):
    _price(env, monkeypatch, (Decimal("2"), Decimal("0"), None))
    con = env.db()
    con.execute("create table if not exists sessions (id text, title text)")
    con.execute("insert into sessions values (?, ?)", ("local-abcdef123456", "Refactor the parser"))
    con.commit()
    con.close()
    rows = _warmup("anthropic/claude-x") + _warmup("p/m")
    rows += [_loss("anthropic/claude-x", _at(0, 10), 2_000_000, session="local-abcdef123456"),
             _loss("p/m", _at(0, 11), 1_000_000)]  # a row from before chats were recorded
    table = _page(env, rows).split("Costliest losses, last 7 days")[1].split("</table>")[0]
    assert "Refactor the parser<small>local-abcdef12</small>" in table
    assert "claude-x" in table and "anthropic/claude-x" not in table
    assert "—" in table and "untitled" not in table


def test_a_missing_state_db_gives_no_titles_and_no_share(env, monkeypatch):
    _price(env, monkeypatch, (Decimal("2"), Decimal("0"), None))
    assert not env.plugin._state_db_path().exists()
    rows = _warmup() + [_loss("p/m", _at(0, 10), 2_000_000, session="local-abcdef123456")]
    page = _page(env, rows)
    assert "no usage counts for these days" in page and "<b>—</b>" in page
    table = page.split("Costliest losses, last 7 days")[1].split("</table>")[0]
    assert "—<small>local-abcdef12</small>" in table


def test_a_broken_state_db_gives_no_titles_and_no_error(env, monkeypatch):
    _price(env, monkeypatch, (Decimal("2"), Decimal("0"), None))
    env.plugin._state_db_path().write_text("not a database", encoding="utf-8")
    rows = _warmup() + [_loss("p/m", _at(0, 10), 2_000_000, session="local-abcdef123456")]
    out = env.plugin._page(rows)
    assert "Costliest losses" in out and "abcdef12" in out


def test_swimlanes_show_a_lane_per_model_from_two_days(env, monkeypatch):
    _price(env, monkeypatch, (Decimal("2"), Decimal("0"), None))
    rows = _warmup("p/a", day=-4) + _warmup("p/b", day=-4)
    rows += [_loss("p/a", _at(-1, 10), 2_000_000), _loss("p/b", _at(0, 10), 1_000_000)]
    page = _page(env, rows)
    assert 'aria-label="Lost per day, by model and cause"' in page
    assert "Tallest bar:" in page and ">a<" in page and ">b<" in page
    assert "Every day, by model and cause, " in page


def test_swimlanes_switch_between_a_day_and_six_hours(env, monkeypatch):
    _price(env, monkeypatch, (Decimal("2"), Decimal("0"), None))
    rows = _warmup("p/a", day=-4) + [_loss("p/a", _at(-1, 10), 2_000_000), _loss("p/a", _at(0, 10), 1_000_000)]
    page = _page(env, rows)
    assert '<div class="steps" data-group="lanes">' in page
    assert 'data-step="1d">' in page and 'data-step="6h">' in page
    assert 'class="step" data-group="lanes" data-step="6h" hidden' in page  # one day shows until switched
    assert f"{_day(_today())} 06h, a: " in page  # the 10:00 loss falls in the 06h-12h slot


def test_live_shows_the_last_three_hours_minute_by_minute(env, monkeypatch):
    _price(env, monkeypatch, (Decimal("2"), Decimal("0"), None))
    now = time.time()
    rows = _warmup("p/m", day=-2) + [_loss("p/m", now - 1800, 1_000_000),
                                     observation(model="p/m", ts=now - 600, gap=90),
                                     _loss("p/m", now - 4 * 3600, 5_000_000)]
    page = _page(env, rows)
    assert "Live, last 3 hours" in page and 'aria-label="Last 3 hours, minute by minute"' in page
    live = page.split('data-id="live"')[1].split("</section>")[0]
    assert "(pause)" in live
    assert "2 calls recorded, 1 lost the cache" in live  # 4 hours ago is out


def test_live_says_so_when_nothing_happened(env):
    page = _page(env, _warmup(day=-2))
    live = page.split('data-id="live"')[1].split("</section>")[0]
    assert "No call recorded in the last 3 hours" in live


def test_every_section_can_be_folded(env, monkeypatch):
    _price(env, monkeypatch, (Decimal("2"), Decimal("0"), None))
    rows = _warmup("p/a", day=-4) + [_loss("p/a", _at(-1, 10), 2_000_000), _loss("p/a", _at(0, 10), 1_000_000)]
    page = _page(env, rows)
    for name in ("fixes", "live", "calls", "daily", "costliest", "pauses"):
        assert f'<section data-id="{name}">' in page
    assert "section.folded" in page


def test_week_tables_show_from_two_weeks_with_the_share_row(env, monkeypatch):
    _price(env, monkeypatch, (Decimal("2"), Decimal("0"), None))
    rows = _warmup(day=-25)
    for day in (-21, -14, -7, 0):
        rows.append(_loss("p/m", _at(day, 10), 1_000_000))
        env.plugin._record_usage("p/m", 10_000_000, _at(day, 9))
    page = _page(env, rows)
    assert "Week by week, by cause" in page and "Week by week, by model" in page
    assert "tokens re-sent, % of all sent" in page and "10.00%" in page
    assert "*</th>" in page  # this week is marked unfinished


def test_one_week_of_history_has_no_week_table(env, monkeypatch):
    _price(env, monkeypatch, (Decimal("2"), Decimal("0"), None))
    rows = _warmup(day=-4) + [_loss("p/m", _at(0, 10), 1_000_000)]
    assert "Week by week" not in _page(env, rows)


def test_every_call_hides_kept_calls_until_asked(env, monkeypatch):
    _price(env, monkeypatch, (Decimal("2"), Decimal("0"), None))
    rows = _warmup() + [_loss("p/m", _at(0, 10), 1000)]
    env.plugin._record_usage("p/m", 10_000, _at(0, 9))
    page = _page(env, rows)
    assert '<input type="checkbox" class="opt" id="show-kept">' in page
    assert "circle.kept{display:none}" in page
    assert '<label class="toggle" for="show-kept">Show the calls that kept the cache</label>' in page
    assert page.count('class="kept"') == 4  # the warm-up calls, hidden
    assert '<polyline class="calls"' in page and "Hermes calls per day (right scale)" in page
    assert "the bigger, the larger the prompt" in page


def test_pause_table_is_an_html_table_with_the_plain_sentence(env):
    rows = [observation(ts=_at(0, 1 + i), gap=400) for i in range(20)]  # enough for a "keep it under" time
    page = _page(env, rows)
    assert '<table class="small pauses">' in page and "<th>keep it under</th>" in page
    assert "Answer within this time and the cache is kept 9 times in 10." in page
    assert "TTL" not in page and "1-6m" in page


def test_pause_table_leaves_out_the_sentence_when_no_time_is_shown(env):
    rows = [observation(ts=_at(0, 1 + i), gap=400) for i in range(6)]  # keep it under: —
    page = _page(env, rows)
    assert '<table class="small pauses">' in page and "<th>keep it under</th>" in page
    assert "9 times in 10" not in page


def test_pause_charts_show_every_busy_model_up_to_ten(env):
    rows = []
    for i in range(12):
        rows += [observation(model=f"p/m{i}", ts=_at(0, 1 + j), gap=400) for j in range(6)]
    page = _page(env, rows)
    assert "<details><summary>Pause charts, per model</summary>" in page
    assert page.count("<h3>") == 10 and page.count("lost after a pause") == 10


def test_pause_charts_skip_the_small_models_once_90_percent_is_shown(env):
    rows = []
    for i, n in enumerate([40, 30, 25, 6]):  # the first three are 95% of the measured pauses
        rows += [observation(model=f"p/m{i}", ts=_at(0, 1 + j % 50), gap=400) for j in range(n)]
    page = _page(env, rows)
    assert page.count("<h3>") == 3 and "p/m3" not in page.split("Pause charts, per model")[1]


def test_no_pause_charts_without_measured_pauses(env):
    page = _page(env, [observation(ts=_at(0, 1 + i), gap=20) for i in range(6)])
    assert "cache lost by pause" not in page and "<details>" not in page


# ---- the command and the browser --------------------------------------------
def test_report_command_writes_the_file_and_prints_its_path(env):
    env.plugin._load_observations = lambda: [observation(ts=_at(0, 1), read=0, cause="rewrite")]
    out = env.plugin._cmd_show("report")
    path = env.home / "cacheguard" / "report.html"
    assert out == f"cacheguard: report written to {path}"
    assert path.read_text(encoding="utf-8").startswith("<!doctype html>")


def test_report_command_never_raises(env):
    def boom():
        raise RuntimeError("disk full")
    env.plugin._load_observations = boom
    assert env.plugin._cmd_show("report") == "cacheguard: could not write the report (disk full)."


def _open_report(env, monkeypatch, platform, environ=None):
    opened = []
    monkeypatch.setattr(env.plugin, "_open_page", lambda path: opened.append(path) or True)
    for key in ("HERMES_DESKTOP", "SSH_CONNECTION"):
        monkeypatch.delenv(key, raising=False)
    for key, value in (environ or {}).items():
        monkeypatch.setenv(key, value)
    env.plugin._load_observations = lambda: []
    return env.plugin._cmd_show("report", platform=platform), opened


def test_report_opens_in_the_browser_on_a_local_desktop_chat(env, monkeypatch):
    out, opened = _open_report(env, monkeypatch, "local")
    path = env.home / "cacheguard" / "report.html"
    assert opened == [path] and out == f"cacheguard: report written to {path} and opened in your browser"


@pytest.mark.parametrize("platform, environ", [
    ("cli", None), ("telegram", None), ("", None),
    ("local", {"HERMES_DESKTOP": "1"}),  # Desktop's Hermes on another machine
    ("local", {"SSH_CONNECTION": "1.2.3.4 5 6.7.8.9 22"}),
])
def test_report_is_not_opened_elsewhere(env, monkeypatch, platform, environ):
    out, opened = _open_report(env, monkeypatch, platform, environ)
    assert opened == [] and out.endswith("report.html")


def test_report_says_only_written_when_no_browser_opens(env, monkeypatch):
    out, _ = _open_report(env, monkeypatch, "local")
    monkeypatch.setattr(env.plugin, "_open_page", lambda path: False)
    assert env.plugin._cmd_show("report", platform="local").endswith("report.html")


def test_open_page_never_raises(env, monkeypatch):
    def boom(url):
        raise RuntimeError("no display")
    monkeypatch.setattr(env.plugin.webbrowser, "open", boom)
    assert env.plugin._open_page(env.home / "x.html") is False


# ---- usage: how much Hermes was used, against the losses --------------------
def _local(ts):
    return datetime.fromtimestamp(ts).date()


def _write_state_db(env, messages=(), sessions=()):
    """A stand-in Hermes state.db: assistant messages by time, and chats with their token counts."""
    con = env.db()
    con.execute("create table if not exists sessions (started_at real, input_tokens int, "
                "cache_read_tokens int, cache_write_tokens int)")
    con.executemany("insert into messages (role, timestamp) values ('assistant', ?)",
                    [(ts,) for ts in messages])
    con.executemany("insert into sessions values (?, ?, ?, ?)", sessions)
    con.commit()
    con.close()


def test_usage_reads_state_db_for_the_days_before_the_counter(env):
    now = time.time()
    old = now - 3 * DAY
    _write_state_db(env, messages=[old, old + 60], sessions=[(now - DAY, 1000, 2000, 0)])
    env.plugin._record_usage("p/m1", 500, now)
    usage = env.plugin._usage(now - 7 * DAY, now + 1)
    assert usage[_local(now)] == {"calls": 1, "tokens": 500}  # the counter: the calls cacheguard watched
    assert usage[_local(old)] == {"calls": 2, "tokens": 0}  # state.db: approximate
    assert usage[_local(now - DAY)] == {"calls": 0, "tokens": 3000}  # input + cache read + cache write
    # a window that ends before the counter started: only state.db has those days
    older = env.plugin._usage(now - 4 * DAY, now - 2 * DAY)
    assert older == {_local(old): {"calls": 2, "tokens": 0}}


def test_usage_is_nothing_without_the_counter_and_without_state_db(env):
    assert not env.plugin._state_db_path().exists()
    assert env.plugin._usage(time.time() - 7 * DAY, time.time() + 1) == {}


def test_usage_keeps_the_counts_it_can_read(env):
    con = env.db()  # Hermes' messages only: no chats table with token counts
    con.execute("insert into messages (role, timestamp) values ('assistant', ?)", (time.time() - DAY,))
    con.commit()
    con.close()
    usage = env.plugin._usage(time.time() - 7 * DAY, time.time() + 1)
    assert usage[_local(time.time() - DAY)] == {"calls": 1, "tokens": 0}


def test_a_broken_state_db_gives_no_usage_and_no_error(env):
    env.plugin._state_db_path().write_text("not a database", encoding="utf-8")
    assert env.plugin._usage(time.time() - DAY, time.time()) == {}


def test_usage_leaves_out_the_days_outside_the_range(env):
    now = time.time()
    env.plugin._record_usage("p/m1", 500, now)
    assert env.plugin._usage(now + DAY, now + 2 * DAY) == {}
