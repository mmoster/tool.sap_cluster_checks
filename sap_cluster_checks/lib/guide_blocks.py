"""Canonical installation command blocks (five-pillar review M1.5).

installation.py (the dynamic guide, -i / --suggest install) and
install_guide.py (the static guide, -G / --guide) used to keep their own
copies of the command snippets. The STONITH "OPTION B" text existed
verbatim in both, and the SAPHana resource snippets had drifted: the
C40 corrections (promoted-max=1, the symmetrical=false order
constraint, the 2000 colocation score) had been applied to only one
copy, so users got different commands depending on the entry point.

These blocks are THE text; both guides print them verbatim. The
SAPHana block is the C40-corrected version (verified against every
captured cluster), with <SID>/<INST> placeholders both callers share.
"""

STONITH_OPTION_B = """
  OPTION B: Test/Dev cluster - Disable STONITH (NOT for production!)
  ~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
  # Disable STONITH for non-production/test clusters only
  sudo pcs property set stonith-enabled=false

  # Verify STONITH is disabled
  pcs property show stonith-enabled

  # To re-enable STONITH later (before going to production):
  sudo pcs property set stonith-enabled=true
"""

SAPHANA_RESOURCES = """
  # Ensure HANA System Replication is configured first!
  # Run as <sid>adm: hdbnsutil -sr_state

  # 1. Create the SAPHanaTopology clone resource
  pcs resource create SAPHanaTopology_<SID>_<INST> SAPHanaTopology \\
      SID=<SID> InstanceNumber=<INST> \\
      op start timeout=600 \\
      op stop timeout=300 \\
      op monitor interval=10 timeout=600 \\
      clone clone-max=2 clone-node-max=1 interleave=true

  # 2. Create the SAPHana promotable resource
  pcs resource create SAPHana_<SID>_<INST> SAPHana \\
      SID=<SID> InstanceNumber=<INST> \\
      PREFER_SITE_TAKEOVER=true \\
      DUPLICATE_PRIMARY_TIMEOUT=7200 \\
      AUTOMATED_REGISTER=true \\
      op start timeout=3600 \\
      op stop timeout=3600 \\
      op monitor interval=61 role=Unpromoted timeout=700 \\
      op monitor interval=59 role=Promoted timeout=700 \\
      op promote timeout=3600 \\
      op demote timeout=3600 \\
      promotable promoted-max=1 clone-max=2 clone-node-max=1 interleave=true notify=true

  # 3. Create the Virtual IP resource
  pcs resource create vip_<SID>_<INST> IPaddr2 \\
      ip=<VIRTUAL_IP> cidr_netmask=<NETMASK> \\
      op monitor interval=10 timeout=20

  # 4. Create the constraints
  pcs constraint order SAPHanaTopology_<SID>_<INST>-clone \\
      then SAPHana_<SID>_<INST>-clone symmetrical=false

  pcs constraint colocation add vip_<SID>_<INST> \\
      with Promoted SAPHana_<SID>_<INST>-clone 2000
"""
