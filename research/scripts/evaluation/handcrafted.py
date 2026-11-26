"""Run five hand-crafted challenge acceptance cases, separate from historical demos."""
from datetime import timedelta
from pathlib import Path
import json
from aeronexus_core.allocation.service import allocate_cuts
from aeronexus_core.contracts.types import CutAllocationRequest
from aeronexus_core.costs.registry import CostRegistry, interpretation
from aeronexus_core.costs.cancel import CancelParams
from aeronexus_core.verification.allocation import verify_allocation
from tests.core.fixtures import T0, TEST_COST_ROWS, leg, snapshot, hub_day
from tests.core.test_allocation import req

reg=CostRegistry.from_rows(TEST_COST_ROWS)
tie_snap=snapshot([
    leg("A","AAA","BBB",60),leg("B","AAA","BBB",120),
    leg("C","AAA","BBB",180),leg("SELF","AAA","AAA",70),
])
jobs=[
 ("HC-01","Zero target",req(0),"OK"),
 ("HC-02","Required and excluded cycles",req(2,mandatory_unit_ids=["C:B0o+B0b"],
        excluded_unit_ids=["C:B1o+B1b"]),"OK"),
 ("HC-03","Capacity infeasibility",req(8),"INFEASIBLE"),
 ("HC-04","No allowed units",req(1,eligible_unit_ids=[]),"ABSTAIN"),
 ("HC-05","Equal cost and same-station exclusion",req(1,snapshot=tie_snap,unit_type="LEG"),"OK"),
]
rows=[]
for case,scenario,request,status in jobs:
    ans=allocate_cuts(request,reg)
    assert ans.status.value==status
    if status=="OK": assert ans.validation["recompute_ok"]
    if case=="HC-01": assert ans.plans[0].unit_ids==[] and ans.plans[0].objective.value==0
    if case=="HC-02":
        assert all("C:B0o+B0b" in p.unit_ids and "C:B1o+B1b" not in p.unit_ids for p in ans.plans)
    if case=="HC-05":
        assert ans.validation["optimal_class_size"]=="3"
        assert all("SELF" not in leg_id for plan in ans.plans for leg_id in plan.leg_ids)
        assert [p.tie_with_rank for p in ans.plans]==[None,1,1]
    rows.append({"case":case,"scenario":scenario,"status":status,
                 "objectives":[p.objective.value for p in ans.plans],
                 "ties":[p.tie_with_rank for p in ans.plans]})
p=CancelParams.from_interpretation(interpretation(reg,"o1_cancel_family_v1"))
bad=verify_allocation(req(1),["fake"],{"fake":["B0o","B1o"]},213.33333333,p,None,{"fake"})
if bad.passed:
    print("ST-02 reproduces: malformed non-reverse pair accepted by the verifier.")
else:
    print("ST-02 no longer reproduces on the current verifier.")
(Path(__file__).parent/"handcrafted.json").write_text(json.dumps({"cases":rows,"verifier_malformed_cycle_passed":bad.passed},indent=2))

