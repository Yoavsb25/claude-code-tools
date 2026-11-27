import sqlite3
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import analyze  # noqa: E402


def make_db(path, rows):
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE merchant_rules (merchant_key TEXT, category TEXT);
        CREATE TABLE categories (key TEXT, name TEXT, counts INTEGER);
        CREATE TABLE own_identifiers (identifier TEXT);
        CREATE TABLE transactions (account_id TEXT, external_id TEXT, date TEXT, amount REAL,
            currency TEXT, merchant_key TEXT, merchant_name TEXT, category TEXT, pot_move INTEGER,
            counterparty TEXT);
        INSERT INTO categories VALUES ('groceries','Groceries',1), ('general','General',1),
            ('investment','Investment',1), ('income','Income',0);
        INSERT INTO merchant_rules VALUES ('t212','investment');
        INSERT INTO own_identifiers VALUES ('me');
    """)
    conn.executemany("INSERT INTO transactions VALUES ('monzo',?,?,?,'GBP',?,?,?,?,?)", rows)
    conn.commit()
    conn.close()


def test_monzo_collects_left_out_payments_and_counts_general(tmp_path):
    db = tmp_path / "w.db"
    make_db(db, [
        ("1", "2026-11-02", -20.0, "ocado", "Ocado", "groceries", 0, None),
        ("2", "2026-11-03", -36.0, "cafe", "Corner Cafe", "general", 0, None),
        ("3", "2026-11-04", -500.0, "t212", "Trading 212", "general", 0, None),
        ("4", "2026-11-05", -50.0, "pot", "Savings pot", "groceries", 1, None),
        ("5", "2026-11-06", -15.0, "x", "Own transfer", "groceries", 0, "me"),
        ("6", "2026-11-07", -9.0, "shop", "Shop", "groceries", 0, None),
        ("7", "2026-11-08", 9.0, "shop", "Shop", "groceries", 0, None),
        ("8", "2026-11-09", 0.0, "goog", "Google", "general", 0, None),
        ("9", "2026-10-30", -99.0, "t212", "Trading 212", "general", 0, None),
    ])
    excluded = []
    txs = analyze.load_monzo_transactions("2026-11", db_path=str(db), excluded=excluded)
    assert {(t["merchant"], t["category"]) for t in txs} == {
        ("Ocado", "Groceries"), ("Corner Cafe", "Uncategorised")}
    reasons = {e["merchant"]: e["reason"] for e in excluded}
    assert reasons == {"Trading 212": "not spending (Investment)", "Savings pot": "pot move",
                       "Own transfer": "transfer between own accounts", "Shop": "refunded 08 Nov"}


def test_load_report_totals_reads_saved_report(tmp_path):
    report = tmp_path / "expense-report-2026-10.md"
    report.write_text(
        "# Expense Report — October 2026\n\n**Total spent:** £1,200.00 (+£50.00 vs September)  \n\n"
        "## By Category\n\n| Category | Total | vs September | # | Avg/txn | Avg/month |\n"
        "|---|---:|---:|--:|--:|--:|\n| Groceries | £400.00 | +£100.00 | 20 | £20.00 | £350.00 |\n"
        "| Charity | £25.00 | +£25.00 | 1 | £25.00 | £5.00 |\n\n---\n\n## Top 10 Transactions\n\n"
        "| Date | Merchant | Category | Amount |\n| 12 Oct | Theatre | Entertainment | £150.00 |\n")
    totals, total = analyze.load_report_totals(report)
    assert totals == {"Groceries": 400.0, "Charity": 25.0}
    assert total == 1200.0


def test_month_fraction():
    assert analyze.month_fraction("2026-11", date(2026, 11, 27)) == 0.9
    assert analyze.month_fraction("2026-10", date(2026, 11, 27)) == 1.0


def test_possibly_missing_pro_rates_and_skips_small_or_irregular():
    avg = {"Groceries": 400.0, "Bills": 30.0, "Trips": 150.0, "Eating out": 300.0}
    got = analyze.possibly_missing({"Groceries": 200.0, "Eating out": 280.0}, avg, 0.9)
    assert [c for c, _, _ in got] == ["Groceries"]


WISE_HEADER = ("ID,Status,Direction,Created on,Finished on,Source name,Source amount (after fees),"
               "Source currency,Target name,Target amount (after fees),Target currency,"
               "Exchange rate,Category\n")


def wise_csv(path, lines):
    path.write_text(WISE_HEADER + "".join(line + "\n" for line in lines))
    return path


def test_wise_non_gbp_balance_uses_gbp_rate(tmp_path):
    f = wise_csv(tmp_path / "march.csv", [
        "CARD_TRANSACTION-1,COMPLETED,OUT,2026-03-10 12:00:00,2026-03-10 12:00:00,Us,"
        "100.00,EUR,Trattoria Test,100.00,EUR,1.00,Eating out",
        "CARD_TRANSACTION-2,COMPLETED,OUT,2026-03-11 12:00:00,2026-03-11 12:00:00,Us,"
        "40.00,GBP,Grocer Test,40.00,GBP,1.00,Groceries",
    ])
    rates = {"EUR": [(date(2026, 3, 1), 1.25)]}
    txs = analyze.load_transactions(str(f), "2026-03", rates=rates)
    assert sorted(round(t["amount_gbp"], 2) for t in txs) == [40.0, 80.0]


def test_wise_card_payment_on_month_end_counts_in_its_month(tmp_path):
    wise_csv(tmp_path / "march.csv", [
        "CARD_TRANSACTION-3,COMPLETED,OUT,2026-03-02 09:00:00,2026-03-02 09:00:00,Us,"
        "10.00,GBP,Cafe Test,10.00,GBP,1.00,Eating out",
    ])
    april = wise_csv(tmp_path / "april.csv", [
        "CARD_TRANSACTION-4,COMPLETED,OUT,2026-03-31 22:00:00,2026-04-01 08:00:00,Us,"
        "25.00,GBP,Shop Test,25.00,GBP,1.00,Shopping",
        "TRANSFER-5,COMPLETED,OUT,2026-03-31 20:00:00,2026-04-01 09:00:00,Us,"
        "60.00,GBP,Landlord Test,60.00,GBP,1.00,Bills",
    ])
    march = analyze.load_transactions(str(tmp_path / "march.csv"), "2026-03", rates={})
    assert {t["merchant"] for t in march} == {"Cafe Test", "Shop Test"}
    apr = analyze.load_transactions(str(april), "2026-04", rates={})
    assert {t["merchant"] for t in apr} == {"Landlord Test"}


def test_wise_payment_split_across_balances_counts_both_parts(tmp_path):
    f = wise_csv(tmp_path / "march.csv", [
        "CARD_TRANSACTION-6,COMPLETED,OUT,2026-03-12 12:00:00,2026-03-12 12:00:00,Us,"
        "20.00,EUR,Station Test,20.00,EUR,1.00,Transport",
        "CARD_TRANSACTION-6,COMPLETED,OUT,2026-03-12 12:00:00,2026-03-12 12:00:00,Us,"
        "8.00,GBP,Station Test,10.00,EUR,1.25,Transport",
    ])
    txs = analyze.load_transactions(str(f), "2026-03", rates={"EUR": [(date(2026, 3, 1), 1.25)]})
    assert len(txs) == 1 and round(txs[0]["amount_gbp"], 2) == 24.0


def test_wise_neighbour_refunds_stay_in_their_month(tmp_path):
    june = wise_csv(tmp_path / "june.csv", [
        "CARD_TRANSACTION-7,COMPLETED,OUT,2026-06-13 12:00:00,2026-06-13 12:00:00,Us,"
        "20.00,GBP,Transit Test,20.00,GBP,1.00,Transport",
    ])
    wise_csv(tmp_path / "july.csv", [
        "CARD_TRANSACTION-8,REFUNDED,IN,2026-07-16 12:00:00,2026-07-16 12:00:00,Transit Test,"
        "20.00,GBP,Us,20.00,GBP,1.00,Transport",
    ])
    assert len(analyze.load_transactions(str(june), "2026-06", rates={})) == 1
