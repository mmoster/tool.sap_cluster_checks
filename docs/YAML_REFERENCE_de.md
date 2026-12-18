# Referenz: `check_dispatch.yaml` und `CHK_*.yaml`

**sap-cluster-checks** (Stand v3.13.0, 2026-12-18) ·
Englische Version: [`YAML_REFERENCE_en.md`](YAML_REFERENCE_en.md) ·
Architektur-Schaubild: [`architecture_healthcheck_de.jpg`](architecture_healthcheck_de.jpg)

Das Verhalten jedes Health Checks wird in **zwei Arten von YAML-Dateien**
deklariert. Sie beantworten unterschiedliche Fragen und werden getrennt
gepflegt:

| Datei | Beantwortet | Ort |
|-------|-------------|-----|
| `check_dispatch.yaml` | **wann und wo** ein Check läuft: Schritt, Phase, Reihenfolge, Parallelität, Gate, Topologie | `sap_cluster_checks/rules/check_dispatch.yaml` |
| `CHK_*.yaml` (31 Dateien) | **was** geprüft wird und **wie**: Datenbeschaffung, Parsing, Validierung, Acceptance-Fälle | `sap_cluster_checks/rules/health_checks/` |

Eine neue Anforderung ist damit reines YAML: eine Regel-Datei + eine
Dispatch-Zeile. Kein Python. Beide Dateien werden beim Start und in CI
gegeneinander validiert.

---

## 1. `check_dispatch.yaml` — das Dispatch-Manifest

### Zweck

Das Manifest verdrahtet Checks mit den drei Prüfschritten (2 Konfiguration,
3 Pacemaker/Corosync, 4 SAP-spezifisch) und deklariert das Ausführungsmodell:

- **Steps** laufen sequenziell; **Phasen innerhalb eines Steps** ebenfalls
  sequenziell (eine spätere Phase sieht die Ergebnisse der früheren — so
  stehen z. B. die Topologie aus `CHK_CLUSTER_TYPE` oder der
  HANA-Installationsstatus aus `CHK_HANA_INSTALLED` den Gates späterer
  Phasen zur Verfügung).
- **Checks innerhalb einer Phase** laufen parallel.
- **Gates** überspringen eine Phase oder einen einzelnen Check zur
  Laufzeit, wenn eine Bedingung nicht erfüllt ist (geschlossenes Gate →
  Ergebnis `SKIPPED` mit Begründung).
- **Topologie-Filter** entfernen Checks, die für die erkannte Topologie
  (`Scale-Up` / `Scale-Out`) nicht zutreffen.

### Struktur

```yaml
steps:
  <step-key>:                 # config | pacemaker | sap
    name: "Anzeigename"       # erscheint in Report/Konsole
    step_number: 3            # Position im Ablauf
    phases:
      - phase: 1              # sequenziell innerhalb des Steps
        parallel: true        # Checks dieser Phase laufen parallel (Default)
        gate: hana_installed  # OPTIONALER Phasen-Gate
        checks:
          - check_id: CHK_SBD_WATCHDOG
            gate: sbd_fencing_in_use    # OPTIONALER Check-Gate
          - check_id: CHK_MAJORITY_MAKER
            topology: [Scale-Out]       # OPTIONALER Topologie-Filter
```

### Felder

| Feld | Ebene | Bedeutung |
|------|-------|-----------|
| `steps.<key>` | oben | Step-Schlüssel: `config`, `pacemaker`, `sap` |
| `name` | Step | Anzeigename |
| `step_number` | Step | Position im 5-Schritt-Ablauf (access=1 … report=5) |
| `phases[]` | Step | sequenzielle Phasen innerhalb des Steps |
| `phase` | Phase | Phasennummer (für Anzeige und Reihenfolge) |
| `parallel` | Phase | ob die Checks der Phase parallel laufen (Default `true`) |
| `gate` | Phase / Check | Laufzeitbedingung; geschlossenes Gate erzeugt `SKIPPED` |
| `checks[].check_id` | Check | muss zu einer `CHK_*.yaml`-Regel passen |
| `checks[].topology` | Check | auf Topologien einschränken, z. B. `[Scale-Out]` |

### Registrierte Gates

| Gate | offen, wenn |
|------|-------------|
| `hana_installed` | mindestens ein Node hat HANA installiert |
| `hana_resource_running` | die HANA-Ressource ist in Pacemaker aktiv |
| `not_legacy_scaleup` | der Cluster ist KEIN Legacy-Scale-Up |
| `sbd_fencing_in_use` | Fencing nutzt tatsächlich SBD (nicht cloud/fence_xvm) |
| `sap_hana_workload` | Workload `sap_hana` erkannt (Erweiterungsnahstelle) |
| `sap_app_workload` | Workload `sap_app` erkannt (ASCS/ERS-Erweiterungspunkt) |

### Validierung

Beim Start (und in CI) wird das Manifest gegen die geladenen Regeln
gekreuzt (`rules/dispatch.py: validate_against_rules`):

- Manifest-Eintrag ohne Regel-Datei → Warnung beim Start
- Regel-Datei ohne Manifest-Eintrag → Warnung; **die Regel läuft nicht**
- unbekannter Gate-Name → Warnung; das Gate **fällt offen aus** (der Check läuft)

Ein defektes Manifest ist ein harter Fehler mit Positionsangabe (bei
`--dispatch-path`-Läufen; das mitgelieferte Manifest bricht den Lauf ab).

### Änderungen risikofrei ausprobieren

```bash
sap-hc --dispatch-path my_dispatch.yaml --describe    # Kopie editieren, vergleichen
sap-hc --rules-path ../review/scratch/one_rule        # einzelnes Regelverzeichnis
```

---

## 2. `CHK_*.yaml` — die Regel-Dateien

### Zweck

Eine Datei pro Check: Spezifikation **und** Evidenz an einem Ort.
Das Drei-Schichten-Modell (sammeln → extrahieren → validieren) läuft
identisch gegen Live-Systeme und offline gegen SOSreports.

### Vollständig annotierte Regel

```yaml
# ============================================================ METADATEN
check_id: CHK_MY_CHECK          # MUSS dem Dateinamen entsprechen (^CHK_[A-Z0-9_]+$)
version: "1.0"                  # gequoted! (YAML parst 1.10 als Float 1.1)
severity: CRITICAL              # CRITICAL | WARNING | INFO
description: Einzeiler für --list-rules und den Report
remediation: >-                 # OPTIONALER Fix-Hinweis; reist mit jedem
  Kurzer Hinweis zur Behebung.  #   Result ins Analyse-YAML und ins PDF
enabled: true                   # false = wird beim Laden übersprungen

# ============================================================ FILTER (alle optional)
optional: false                 # true = Fehler ist informativ, ohne Exit-Code-Impact
hana_nodes_only: false          # Majority-Maker-/App-Nodes überspringen
skip_standby: false             # Standby-Nodes überspringen
topology_filter: [Scale-Out]    # Sicherheitsnetz neben der Dispatch-Topologie
workload_filter: [sap_app]      # sap_hana | sap_app | Liste (ASCS/ERS-Erweiterungspunkt)

# ============================================== SCHRICHT 1: DATENBESCHAFFUNG
source_definitions:             # mindestens eine Quelle ist Pflicht
  live_cmd: "crm_mon -1 2>/dev/null | grep -iE 'quorate'"  # SSH/lokal/Ansible
  sos_path: "sos_commands/corosync/corosync-quorumtool_-s" # Pfad/Glob im SOSreport
  sos_path_alternates: [etc/corosync/corosync.conf]        # Fallbacks, in Reihenfolge
  sos_cmd: "pcs -f {file} ..."  # Offline-Kommando auf einer SOSreport-Datei
  sos_cmd_file: "sos_commands/pacemaker/cib.xml"           # nur zusammen mit sos_cmd
  timeout: 30                   # Default: 15 s
  preflight_check: true         # Verfügbarkeit des Kommandos vorab prüfen (Default)

# ==================================================== SCHRITT 2: PARSING
parser:
  type: regex                   # heute nur regex; neue Typen = Engine + Schema
  multiline: true               # über die gesamte Ausgabe matchen
  search_patterns:
    - name: quorate             # Schlüssel für expectations und ${name}-Platzhalter
      regex: "Quorate:\\s*Yes"  # Python-Regex; | Block Skalars brauchen kein \\d
      group: 0                  # Capture-Gruppe, 0 = ganzer Match
      find_all: false           # alle Matches, mit ", " verbunden

# ==================================================== SCHRITT 3: VALIDIERUNG
validation_logic:
  scope: cluster                # cluster | node | per_node | any_node | all_nodes_equal
  match_mode: all               # all | any
  cluster_retry_if: <key>       # Cluster-Scope: am nächsten Node erneut versuchen, wenn Key einen Wert hat
  compare_keys: [pacemaker_version]  # nur bei scope: all_nodes_equal
  type: detection               # Info-Sammler ohne expectations
  custom_check: hadr_hooks_validation  # nur wenn Operatoren es nicht ausdrücken können
  expectations:
    - key: quorate              # referenziert einen search_patterns-Namen
      operator: exists          # einer von 13 Operatoren, siehe Tabelle
      value: true               # Referenzwert (exists/not_exists ignorieren ihn)
      severity: WARNING         # OPTIONALER Override pro Expectation
      message: "Kein Quorum"    # Fehlermeldung; unterstützt ${key}-Platzhalter
      pass_message: "..."       # OPTIONAL, für Info-Operatoren

# ============================================== SPEZIFIKATION + EVIDENZ
acceptance:
  - case: healthy               # Test-ID <CHECK_ID>/healthy; eindeutig pro Regel
    input: |                    # ODER input_file: (tests/rules/fixtures/<CHECK_ID>/)
      Quorate:    Yes
    expect:
      status: PASSED            # + optional severity, parsed (Teilmenge),
      parsed: {quorate: "Quorate:    Yes"}   # message_contains, not_message_contains
```

### Scopes

| Scope | Verhalten |
|-------|-----------|
| `cluster` | ein Node vertritt den Cluster (`cluster_retry_if`-Failover) |
| `node` | Alias von `per_node` |
| `per_node` | jeder Node wird unabhängig bewertet (Default) |
| `any_node` | bestanden, wenn mindestens ein Node besteht |
| `all_nodes_equal` | die `compare_keys`-Werte müssen auf allen Nodes identisch sein |

### Operatoren (13)

| Operator | Semantik |
|----------|----------|
| `exists` / `not_exists` | Wert vorhanden / abwesend |
| `eq` / `ne` | gleich / ungleich |
| `in` / `not_in` | Mitglied in einer Liste (oder Gleichheit bei skalarem Wert) |
| `contains` | Teilstring |
| `regex` | `re.search` auf dem geparsten Wert |
| `gt` / `lt` | numerischer Vergleich, fail-closed bei nicht-numerischer Eingabe |
| `info_if_exists` | besteht immer; zeigt `pass_message`, wenn der Key existiert |
| `in_if_exists` / `gt_if_exists` | wie `in` / `gt`, bestehen aber, wenn der Key fehlt (Live-only Sonden in Offline-Replays) |

### Validierung und Werkzeuge

| Werkzeug | Wirkung |
|-----------|---------|
| `schema/rule.schema.json` | der formale Kontrakt; Editoren validieren live (VS Code `yaml.schemas`) |
| `tests/unit/test_rule_schema.py` | validiert jede Regel in CI, inkl. Mutation-Tests |
| Schema-Guard im Loader (v3.12+) | eine schema-invalide Regel wird beim Laden mit der präzisen Schema-Meldung übersprungen |
| `tests/rules/test_acceptance.py` | treibt jeden `acceptance`-Fall durch die echte Engine; Gate: jede enabled Regel braucht ≥ 1 Fall |
| `sap-hc --try-rule CHK_X.yaml` | Schema + Acceptance offline beim Schreiben (Exit 0/1/2) |
| `sap-hc --describe CHK_X` | installierte Regel + Fälle + Remediation im Detail |

### Ergebnis-Kontrakt: Regel-YAML → Analyse-YAML

Jeder Check erzeugt einen Eintrag pro Auswertungseinheit in der
`results:`-Liste des Analyse-YAML — das PDF rendert ausschließlich
aus dieser Datei:

| Regel-YAML | → | Result-Feld |
|------------|---|-------------|
| `check_id` / `description` | → | `check_id` / `description` |
| `severity` (Expectation-Override gewinnt) | → | `severity` |
| Engine-Bewertung der `expectations` | → | `status` (PASSED/FAILED/SKIPPED/ERROR) |
| `expectations[].message` (`${key}` substituiert) | → | `message` |
| `remediation` | → | `remediation` (ab v3.13.0) |
| `parser`-Extraktionen | → | `details.parsed` |
| durchgefallene Expectations | → | `details.failed` (jede mit ihrer Meldung) |
| `optional` | → | `details.optional` |
| `pass_message` (Info-Operatoren) | → | `details.info_messages` |
| Ausführungskontext | → | `node` (bzw. `<node> (cluster)`) |
| Gate geschlossen / Filter | → | `status: SKIPPED` + Begründung in `message` |

---

## 3. Der Arbeitsablauf

```bash
# 1. Regel schreiben (nur YAML)
sap-hc --try-rule CHK_MY_CHECK.yaml          # Schema + Fälle, offline (0/1/2)
# 2. registrieren: eine Zeile in check_dispatch.yaml
#    (sap-hc warnt beim Start, wenn eine Regel fehlt)
# 3. eine Zeile in der Check-Tabelle von docs/EXTENDING_HEALTH_CHECKS.md
#    (CI-gepinnt gegen die Regel-YAMLs)
# 4. laufen lassen: der Check erscheint in Konsole, Exit-Code, Analyse-YAML und PDF
```

Siehe auch: die Architektur-Schaubilder
[`architecture_healthcheck_de.jpg`](architecture_healthcheck_de.jpg) /
[`architecture_healthcheck_en.jpg`](architecture_healthcheck_en.jpg)
und [`docs/EXTENDING_HEALTH_CHECKS.md`][ext] im Tool-Repo.

[ext]: https://github.com/mmoster/tool.sap_cluster_checks/blob/main/docs/EXTENDING_HEALTH_CHECKS.md
