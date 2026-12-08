"""Tests for the Red Hat documentation URL table.

get_redhat_doc_urls (lib/installation.py, consumed by the PDF
documentation-references section and the install guides) is pure -
these tests pin the version-dependent slugs offline. Network reachability
is deliberately NOT tested.
"""

from tool.sap_cluster_checks.lib.installation import get_redhat_doc_urls

EXPECTED_KEYS = {
    "ha_clusters",
    "ha_quorum",
    "ha_fencing",
    "sap_solutions",
    "sap_scale_up",
    "sap_scale_out",
    "sap_multitarget_dr",
}


def test_keys_complete_for_all_versions():
    for v in (8, 9, 10, 11):
        assert set(get_redhat_doc_urls(v).keys()) == EXPECTED_KEYS


def test_all_urls_are_https_docs_redhat():
    for v in (8, 9, 10):
        for key, url in get_redhat_doc_urls(v).items():
            assert url.startswith("https://docs.redhat.com/en/documentation/"), (v, key, url)


def test_rhel9_uses_deploying_slugs():
    urls = get_redhat_doc_urls(9)
    assert "/red_hat_enterprise_linux_for_sap_solutions/9/" in urls["sap_scale_up"]
    assert "deploying_sap_hana_scale-up_system_replication" in urls["sap_scale_up"]
    assert "deploying_sap_hana_scale-out_system_replication" in urls["sap_scale_out"]


def test_rhel8_uses_automating_slugs():
    urls = get_redhat_doc_urls(8)
    assert "/red_hat_enterprise_linux_for_sap_solutions/8/" in urls["sap_scale_up"]
    assert "automating_sap_hana_scale-up_system_replication" in urls["sap_scale_up"]
    assert "automating_sap_hana_scale-out_system_replication" in urls["sap_scale_out"]


def test_rhel10_ha_urls_use_10_but_sap_guides_fall_back_to_9():
    """RHEL 10 HA docs exist; SAP deployment guides fall back to RHEL 9 URLs."""
    urls = get_redhat_doc_urls(10)
    assert "/red_hat_enterprise_linux/10/html/" in urls["ha_clusters"]
    assert "/red_hat_enterprise_linux_for_sap_solutions/9/" in urls["sap_scale_up"]
    assert "/red_hat_enterprise_linux_for_sap_solutions/10/" not in urls["sap_scale_up"]


def test_default_is_rhel9():
    assert get_redhat_doc_urls() == get_redhat_doc_urls(9)


def test_quorum_and_fencing_are_assemblies_of_the_ha_guide():
    urls = get_redhat_doc_urls(9)
    for key in ("ha_quorum", "ha_fencing"):
        assert urls[key].startswith(urls["ha_clusters"].rstrip("/"))
        assert "assembly_" in urls[key]
