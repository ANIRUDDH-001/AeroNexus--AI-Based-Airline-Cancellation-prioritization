# Local-only artifacts — reproducibility manifest

These files stay in the confidential root (`AERONEXUS_CONFIDENTIAL_ROOT`, default `~/AeroNexus-Confidential`) under the
data agreement. They are listed here by relative path and SHA-256 so that anyone with authorised access can confirm they
have the exact artifact the published aggregates came from. Hashes reveal nothing about content.

Also local-only, not hashed individually: raw source extracts, canonical parquet tables, feature tables, trained
models (`models/`), per-row experiment outputs (`experiments/*/instances.csv`, `per_event.csv`, `leg_fidelity.csv`,
`runs/`), the controller-review database and the redaction register.

## Restricted-content scripts (embed raw source headers, cost labels or machine paths)

| path | bytes | sha256 |
|---|---|---|
| `research/f1_semantics.py` | 4071 | `1f26b7ae288e74647b1e75ecd52d542b2f79e754df6b3992436c05b56bb3d87d` |
| `research/f2_resolution.py` | 6011 | `63cac22b4cb12032e85ffc1c15d0ae4b1fa5a847d8f56373db321db24d0c3c15` |
| `research/foundation.py` | 15160 | `0b4b556370de1a16b4adcc3840ff0b2cba58a6f07ca800c413cccfd2118fe98b` |
| `research/w5_cost_registry.py` | 6760 | `1a8c997ed422ade872bcc855195b10d7cf9ba39695480a1d7a6ca72ec80fa62e` |
| `research/seed_ledger.py` | 6001 | `4b619f473bbcf12b72ec1da24929dd1edd5e6f1857340b23d95d711be5e7732f` |
| `submission/student_track/evidence/recheck_evidence.py` | 5611 | `1ee7112fb0dd269affeed76a2f7f6f1d7334616e44e96ac7a077ac50de9211eb` |

## Per-case / per-flight evidence

| path | bytes | sha256 |
|---|---|---|
| `submission/student_track/evidence/cost_eval_cases.json` | 675914 | `b52dbcc51eb527c43cff5110c39f502c45cdf076f5aead0f2f5dd587aa98c52b` |
| `submission/student_track/evidence/cost_eval_cases_reconciled.json` | 572984 | `eafdf29c01babebc3abd4724e6d9cd9821f5a077e544287f9c86fbbb3edb4405` |
| `submission/student_track/evidence/historical_cases.json` | 151863 | `fdac45048f657ddf96fc4b2da167b9f81e641a30a34d633b39b5c7d4205501b7` |
| `submission/student_track/evidence/final_loopback_cases.json` | 1796 | `d1a581135f12032fb51abf5703f5502364ed72bb357d2d0dc42fdb328b49a894` |
| `submission/student_track/evidence/observed_rotation.json` | 383 | `c8fbf926ab30851b7a163aa16f9f79a6ff1e633fef12aeb4fd5a58ae33408930` |

## Cost parameters

| path | bytes | sha256 |
|---|---|---|
| `data/canonical/costs_v1.json` | 16053 | `ac16581c87ae852e8cc89c0e55e9e38848fe2d98d89c1b05410655f0550d11b3` |
| `data/canonical/cost_terms_v1.json` | 1145 | `dfea34f13c05605df8c975d36b0511fe2e7a3734d9a7b0ebe8a5ba610b779b5c` |
| `handoff/cost_semantics_registry_v1.md` | 24324 | `9a012fc2b77559d4423500a3e12ac715e07521cf85a8ab4a271948266fb2be52` |
| `handoff/cost_semantics_registry_v1.csv` | 12634 | `589a9ff5ec5c379739769a212c5dc32a05aa1c03bc0f32754a1833b0dcc32808` |

## Process registry (PIDs, commands, local paths)

| path | bytes | sha256 |
|---|---|---|
| `ledger/process_registry.jsonl` | 82553 | `df4685ce6bc7fd4625164f5e91ddc0e89cbf2d26d341e9abeaab6e952011b5da` |

## Serving bundle pointer

| path | bytes | sha256 |
|---|---|---|
| `models/serving/CURRENT.json` | 342 | `7e616b3c590f92b02c7b5c54952b01347fad3e7880a72758e75b11b1de628b23` |

## Sustained-cache benchmark raw output

| path | bytes | sha256 |
|---|---|---|
| `experiments/C_cache_sustained/before_HEAD_10a9190.json` | 16231 | `34af7d072ac77296a34bb7c6e1100d453cc3ffbaa5f585ae56d1a2fc575f751f` |
| `experiments/C_cache_sustained/after_fix.json` | 16198 | `e25178c07c2acc40c1ec8ff1c6f8481dfae30ba5bfb8a22d76dba889c74641a9` |

## Release E2E outputs

| path | bytes | sha256 |
|---|---|---|
| `release/e2e_container_20261126_run.json` | 49333 | `506cf79f2e14904b8f21775d0bb25c4b6aec22220c0846df05fa33d5bfd65cc1` |
| `release/e2e_container_20261126_persist.json` | 98 | `20711cbb637a2f8d27d2448b2b34e2c3287a4d111b91c2650a1289f277ff5936` |

