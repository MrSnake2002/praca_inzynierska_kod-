from iot_edge import loadgen


def test_loadgen_record_is_canonical(validate):
    rec = loadgen.make_record("test-obciazenie", "symulator-001", 7)
    validate(rec)
    assert rec["source"]["adapter"] == "symulator" and rec["kind"] == "event" and rec["seq"] == 7
