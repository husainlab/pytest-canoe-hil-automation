from io_control.tests.test_io_control_cases import _CASES


def test_imported_test_case_inventory_is_intact():
    cases = [item.values[0] for item in _CASES]
    test_case_ids = [case.testcase_id for case in cases]
    titles = [case.title for case in cases]

    assert len(cases) == 10
    assert all(test_case_ids)
    assert all(tid.startswith("IOC-") for tid in test_case_ids)
    assert len(set(test_case_ids)) == len(test_case_ids)
    assert all(titles)
