from supermarket.core.ids import uuid7


def test_uuid7_version_and_order():
    ids = [uuid7() for _ in range(2000)]
    assert all(i.version == 7 for i in ids)
    assert ids == sorted(ids) and len(set(ids)) == 2000
