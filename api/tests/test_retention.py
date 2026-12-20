from supermarket.ops.retention import BACKUP_NAME_RE, select_for_deletion


def name(day: int, month: int = 12, year: int = 2026, hhmmss: str = "023000") -> str:
    return f"supermarket-{year}{month:02d}{day:02d}T{hhmmss}Z.dump.age"


def test_retention_keeps_dailies_and_weeklies():
    names = [name(d) for d in range(1, 32)]
    doomed = select_for_deletion(names + ["notes.txt"], keep_daily=7, keep_weekly=4)
    kept = set(names) - set(doomed)
    assert {name(d) for d in range(25, 32)} <= kept
    # The 4 newest ISO weeks are 50..53 of 2026. Their newest backups are Dec 13, 20, 27 and 31;
    # the last two are already among the 7 dailies, so only Dec 13 and Dec 20 are extra.
    assert kept == {name(d) for d in range(25, 32)} | {name(13), name(20)}
    assert "notes.txt" not in doomed


def test_ignores_names_that_do_not_match():
    junk = [
        "notes.txt",
        "supermarket-20261201T023000Z.dump.age.partial",
        "supermarket-20261201T023000Z.dump.age.manifest.json",
        "supermarket-2026120T023000Z.dump.age",
        "other-20261201T023000Z.dump.age",
        "../supermarket-20261201T023000Z.dump.age",
    ]
    assert select_for_deletion(junk, keep_daily=0, keep_weekly=0) == []
    assert not any(BACKUP_NAME_RE.fullmatch(j) for j in junk)


def test_never_deletes_the_newest_backup_even_with_keep_daily_zero():
    names = [name(1), name(2), name(3)]
    assert select_for_deletion(names, keep_daily=0, keep_weekly=0) == [name(1), name(2)]
    assert select_for_deletion([name(1)], keep_daily=0, keep_weekly=0) == []
    assert select_for_deletion([], keep_daily=0, keep_weekly=0) == []


def test_weekly_keeps_newest_backup_of_each_iso_week_across_year_boundary():
    # 2026-12-28..2027-01-03 is ISO week 53 of 2026; 2027-01-04 starts week 1 of 2027.
    names = [name(29), name(31), name(2, 1, 2027), name(4, 1, 2027), name(5, 1, 2027)]
    doomed = select_for_deletion(names, keep_daily=1, keep_weekly=2)
    # daily: Jan 5. Weeks: 2027-W01 (newest Jan 5, kept) and 2026-W53 (newest Jan 2).
    assert set(names) - set(doomed) == {name(5, 1, 2027), name(2, 1, 2027)}


def test_multiple_backups_per_day_are_ordered_by_time_and_result_is_deterministic():
    a = name(5, hhmmss="010000")
    b = name(5, hhmmss="230000")
    assert select_for_deletion([b, a], keep_daily=1, keep_weekly=0) == [a]
    assert select_for_deletion([a, b], keep_daily=1, keep_weekly=0) == [a]


def test_retention_module_is_pure():
    import supermarket.ops.retention as mod

    source = open(mod.__file__).read()
    for banned in ("sqlalchemy", "fastapi", "psycopg"):
        assert banned not in source
