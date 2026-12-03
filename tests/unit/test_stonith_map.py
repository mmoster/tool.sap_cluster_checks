"""Unit tests for pcmk_host_map parsing in the report generator.

The pcs output captures pcmk_host_map with surrounding quotes and
embedded spaces; fence_xvm maps are SPACE-separated while fence_sbd maps
are semicolon-separated. The PDF host-mapping table must see clean
node/target pairs in every shape (ported from sap_hana_healthcheck and
extended with the space-separated form found on the scale-out cluster).
"""

from tool.sap_cluster_checks.report_generator import parse_pcmk_host_map


def test_clean_semicolon_value():
    assert parse_pcmk_host_map("hana-03:hana-03;hana-04:hana-04") == [
        ("hana-03", "hana-03"),
        ("hana-04", "hana-04"),
    ]


def test_quoted_value_with_spaces():
    # Exactly what the pcs output capture produced (live hana2_cluster)
    assert parse_pcmk_host_map('" hana-03:hana-03;  hana-04:hana-04 "') == [
        ("hana-03", "hana-03"),
        ("hana-04", "hana-04"),
    ]


def test_space_separated_fence_xvm():
    # fence_xvm style (live scale-out cluster): pairs separated by spaces
    assert parse_pcmk_host_map('"hana-03:hana-03 hana-04:hana-04"') == [
        ("hana-03", "hana-03"),
        ("hana-04", "hana-04"),
    ]


def test_quoted_space_separated_with_inner_spaces():
    assert parse_pcmk_host_map('" hana-03:hana-03   hana-04:hana-04 "') == [
        ("hana-03", "hana-03"),
        ("hana-04", "hana-04"),
    ]


def test_single_mapping_and_colon_in_target():
    # Targets may contain colons (IPv6, URIs) - only the FIRST colon splits
    assert parse_pcmk_host_map("n1:[2001:db8::1]") == [("n1", "[2001:db8::1]")]


def test_garbage_entries_skipped():
    assert parse_pcmk_host_map(";;;n1:t1;;no-colon; ;") == [("n1", "t1")]


def test_empty_and_none():
    assert parse_pcmk_host_map("") == []
    assert parse_pcmk_host_map(None) == []
