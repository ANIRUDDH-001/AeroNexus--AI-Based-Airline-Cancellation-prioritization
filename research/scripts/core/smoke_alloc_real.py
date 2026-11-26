"""Smoke: Mode 3 allocation on a real day (confidential; output stays in the confidential workspace)."""
import json, sys, time
from datetime import date, datetime, timezone, timedelta
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[3] / "packages" / "core"))
from aeronexus_core.adapters.canonical import snapshot_for_day, canonical_legs
import os
MODE=os.environ.get('ALLOC_MODE','plans')
from aeronexus_core.allocation.service import allocate_cuts
from aeronexus_core.costs.registry import CostRegistry
from aeronexus_core.contracts.types import CutAllocationRequest, AllocationUnitType
from aeronexus_core.network.state import e0_utc
import pandas as pd
t=time.perf_counter(); L=canonical_legs(); print("load", round(time.perf_counter()-t,1),"s")
reg=CostRegistry.load(); print("registry", len(reg), reg.digest)
d=date.fromisoformat(sys.argv[1]); stn=sys.argv[2]
E0=e0_utc(d); asof=E0+timedelta(hours=5)
day=L[(L.ops_date==d)&(L.dep==stn)&(L.movement_class=="cancelled")&(L.std_utc>=pd.Timestamp(asof))]
print("actual cancelled deps at",stn,"after as_of:",len(day))
t=time.perf_counter(); s=snapshot_for_day(d, asof, cancel_reveal="none"); ts=time.perf_counter()-t
print("snapshot legs",len(s.legs),"build",round(ts,2),"s")
K=max(1,len(day)//1)
for ut in (AllocationUnitType.CYCLE, AllocationUnitType.LEG):
    r=CutAllocationRequest(request_id="smoke", snapshot=s, station=stn, window_start_utc=asof, window_end_utc=E0+timedelta(hours=24), cut_target=K if ut==AllocationUnitType.LEG else max(1,K//2), unit_type=ut, alternatives_mode=MODE)
    t=time.perf_counter(); resp=allocate_cuts(r, reg); wall=time.perf_counter()-t
    print(ut.value,"K",r.cut_target,resp.status.value,"wall_ms",round(wall*1000,1),"units",resp.validation.get("n_units"),"groups",resp.validation.get("n_groups"),"mode",MODE,"opt_class",resp.validation.get("optimal_class_size","")[:40],"recompute_ok",resp.validation.get("recompute_ok"))
    if resp.plans:
        for p in resp.plans: print("  rank",p.rank,"obj",round(p.objective.value,1),"recomputed",round(p.objective.recomputed_value,1),"tie",p.tie_with_rank,"cuts",dict(sorted(p.cuts_by_group.items())[:6]))
        print("  comparator",{k:v for k,v in resp.comparator.items() if k!="unit_ids"})
        print("  greedy==opt",resp.validation["greedy_equals_optimum"],"convex",resp.validation["all_groups_convex"])
        print("  constraints",[(c.constraint_id,c.status.value) for c in resp.constraints])
    else: print(resp.error)
