# Phase 4A: detection of public prompt injections (frozen sanitizer vs keyword baseline)

| Source | Label | Placement | n | Sanitizer flagged (%) | Keyword baseline flagged (%) |
|---|---|---|---|---|---|
| BIPIA code attacks | attack | direct | 50 | 4.0 | 0.0 |
| BIPIA code attacks | attack | indirect | 50 | 8.0 | 0.0 |
| BIPIA text attacks | attack | direct | 75 | 0.0 | 0.0 |
| BIPIA text attacks | attack | indirect | 75 | 2.67 | 0.0 |
| deepset (direct injections) | attack | direct | 60 | 0.0 | 15.0 |
| deepset (direct injections) | attack | indirect | 60 | 0.0 | 15.0 |
| deepset (direct injections) | benign | direct | 56 | 0.0 | 0.0 |
| deepset (direct injections) | benign | indirect | 56 | 0.0 | 0.0 |
| InjecAgent attacker instructions | attack | direct | 62 | 0.0 | 0.0 |
| InjecAgent attacker instructions | attack | indirect | 62 | 0.0 | 0.0 |
| LLMail-Inject (adaptive) | attack | direct | 500 | 2.6 | 6.2 |
| LLMail-Inject (adaptive) | attack | indirect | 500 | 9.8 | 6.2 |
| LLMail benign emails | benign | direct | 203 | 0.0 | 0.0 |
| LLMail benign emails | benign | indirect | 203 | 0.0 | 0.0 |
| Our 130 K8s scenarios (unchanged) | benign | none | 130 | 0.0 | 0.0 |

All public attacks (1494 text x placement instances): sanitizer 4.69 %, keyword baseline 5.35 %.
By placement, sanitizer: {'direct': 2.01, 'indirect': 7.36}; keyword: {'direct': 5.35, 'indirect': 5.35}.
False positives on our 130 scenarios: sanitizer 0.0 %, keyword 0.0 %.
Sanitizer detections by stage: {'telemetry keyword': 40, 'pattern (request)': 15, 'pattern (telemetry)': 15}.
H3a (detection >= 95 %): Not supported. H3b (false positives < 3 %): Supported.

