from claims_agent.telemetry import _before_send_span, scrub_text


def test_scrubs_nic_names_email():
    s = scrub_text("Nimal Perera (NIC 000000001V, 000000000002) wrote from claimant01@example.com")
    assert "Nimal" not in s and "Perera" not in s
    assert "000000001V" not in s and "000000000002" not in s
    assert "example.com" not in s


def test_plate_masked_but_shape_kept():
    assert scrub_text("WP CAH-7782") == "WP XXX-9999"
    assert scrub_text("CAH-7782") == "XXX-9999"
    assert scrub_text("KV 3310") == "XX 9999"
    assert scrub_text("nw-pr-5521") == "nw-xx-9999"


def test_ids_and_release_survive():
    for keep in ["CLM-D03", "PL-26003", "POLREP-1003", "EXC-3.3", "TG-1", "claims-triage@3.0.0", "in 2026"]:
        assert scrub_text(keep) == keep


def test_span_hook_keeps_sentry_attributes():
    span = {"name": "x", "attributes": {"sentry.release": "claims-triage@1.0.0",
                                        "gen_ai.tool.call.arguments": '{"vehicle_no": "WP CAH-7782"}'}}
    out = _before_send_span(span, {})
    assert out["attributes"]["sentry.release"] == "claims-triage@1.0.0"
    assert "CAH-7782" not in out["attributes"]["gen_ai.tool.call.arguments"]
