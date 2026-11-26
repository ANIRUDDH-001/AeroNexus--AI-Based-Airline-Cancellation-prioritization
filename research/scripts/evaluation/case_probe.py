"""Run serial student-track cases through the integrated local ASGI product."""
from datetime import datetime, timedelta, timezone
from itertools import combinations
from pathlib import Path
from time import perf_counter
from collections import Counter
import json

from aeronexus_core.allocation.solver import Group, solve
from random import Random
from math import comb

HERE = Path(__file__).parent
IST = timezone(timedelta(hours=5, minutes=30))

def exhaustive():
    rng = Random(77103)
    compared = 0
    for _ in range(400):
        groups = []
        for g in range(rng.randint(1, 4)):
            name = chr(65 + g)
            n = rng.randint(1, 3)
            ids = [f"{name}-{i}" for i in range(n)]
            mandatory = frozenset(u for u in ids if rng.random() < .18)
            groups.append(Group(name, ids, [rng.randint(-4, 5) for u in ids],
                                [0] + [rng.randint(-6, 8) for u in ids], mandatory))
        ids = sorted(u for g in groups for u in g.unit_ids)
        ordered = ids.copy()
        rng.shuffle(ordered)
        rank = {u: i for i, u in enumerate(ordered)}
        mandatory = set.union(set(), *(set(g.mandatory) for g in groups))
        target = rng.randint(len(mandatory), len(ids))
        brute = []
        for selected in combinations(ids, target):
            picked = set(selected)
            if not mandatory <= picked:
                continue
            counts = tuple(sum(u in picked for u in g.unit_ids) for g in groups)
            cost = sum(int(g.count_cost[m]) + sum(int(c) for u,c in zip(g.unit_ids,g.unit_cost) if u in picked)
                       for g,m in zip(groups,counts))
            order = tuple(u in picked for u in reversed(ordered))
            brute.append((cost, order, selected, counts))
        brute.sort()
        for mode in ("plans", "values", "allocations"):
            expected = {}
            for row in brute:
                key = row[{"plans": 2, "values": 0, "allocations": 3}[mode]]
                expected.setdefault(key, (row[0], row[2]))
            result = solve(groups, target, 3, mode=mode, rank=rank)
            assert result.alternatives_exact
            assert [(p.cost, p.units) for p in result.plans] == list(expected.values())[:3]
            assert result.optimal_class_size == sum(row[0] == brute[0][0] for row in brute)
            compared += 1
    big = solve([Group("G", [f"U{i:03}" for i in range(160)], [0]*160, [0]*161)],80)
    assert big.optimal_class_size == comb(160,80) and len(big.plans)==3
    nonconvex = solve([Group("A", ["a","b"],[0,0],[0,5,5]),
                      Group("B", ["c","d"],[0,0],[0,3,30])],2)
    assert nonconvex.optimum == 5 and nonconvex.greedy == 8
    (HERE/"independent_solver.json").write_text(json.dumps({"fixtures":400,"mode_comparisons":compared,
        "large_tie_class":str(big.optimal_class_size),"tied_plans_returned":3,
        "nonconvex_optimum":5,"nonconvex_greedy":8},indent=2),encoding="utf-8")

def call(client, route, body=None, **params):
    start=perf_counter()
    reply=(client.get("/v1/"+route,params=params) if body is None else
           client.post("/v1/"+route,json=body,params=params))
    return reply.status_code, reply.json(), round((perf_counter()-start)*1000,1)

def run():
    from fastapi.testclient import TestClient
    from aeronexus_api.operations import app
    results=[]
    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        health=call(client,"health")[1]
        print("Health", health["status"], flush=True)
        events=sorted(call(client,"events")[1]["data"],key=lambda e:(-e["cancellations"],e["peak"]))
        distinct=list({e["peak"]: e for e in reversed(events)}.values())[::-1]
        assert len(distinct)>=3
        event_a,event_b,event_c=distinct[0],distinct[1],distinct[-1]
        jobs=[
            ("ST-01",event_a,6,3,"CYCLE","plans","open"),
            ("ST-02",event_b,6,2,"CYCLE","plans","open"),
            ("ST-03",event_c,12,5,"LEG","values","open"),
            ("ST-04",event_a,9,3,"LEG","allocations","restricted"),
            ("ST-05",event_b,12,0,"CYCLE","plans","infeasible"),
            ("ST-06",event_c,6,1,"CYCLE","plans","empty"),
            ("ST-07",event_a,6,0,"CYCLE","plans","recovery"),
        ]
        for label,event,h,k,units,mode,kind in jobs:
            day=event["peak"]
            station=max(event["stations"],key=event["stations"].get)
            cutoff=datetime.fromisoformat(day).replace(hour=h,tzinfo=IST).isoformat()
            scope=dict(day=day,as_of_utc=cutoff,station=station,start_minute=h*60,end_minute=1440)
            row={"case":label,"event":{"peak":day,"observed_cancellations":event["cancellations"]},
                 "scenario":kind,"request":scope.copy()}
            if kind=="recovery":
                code,ans,ms=call(client,"recovery",scope)
                data=ans["data"]
                assert code==200
                row.update(status=data["status"],abstention=data.get("abstention"),
                           plans_count=len(data["plans"]),runtime_ms=ms,search=data.get("search"))
            else:
                req={**scope,"cut_target":k,"unit_type":units,"alternatives_mode":mode}
                _,preview,_=call(client,"candidates",{**req,"cut_target":0})
                opts=preview["data"]["units"]
                row["unrestricted_candidates"] = len(opts)
                if kind=="infeasible":
                    req["cut_target"]=len(opts)+1
                if kind=="empty":
                    req["eligible_unit_ids"]=[]
                if kind=="restricted":
                    assert len(opts)>=10
                    req.update(eligible_unit_ids=[v["unit_id"] for v in opts[:10]],
                               mandatory_unit_ids=[opts[0]["unit_id"]],excluded_unit_ids=[opts[1]["unit_id"]])
                code,raw,ms=call(client,"allocate",req)
                ans=raw["data"]
                row.update(request=req,status=ans["status"],runtime_ms=ms,error=ans.get("error"),
                           abstention=ans.get("abstention"),snapshot=raw.get("provenance",{}).get("snapshot_id"),
                           dataset=raw.get("provenance",{}).get("dataset_version"),
                           candidates=[{key:v[key] for key in ("unit_id","leg_ids")} for v in opts],
                           plans=[{key:v.get(key) for key in ("rank","unit_ids","objective","tie_with_rank","cuts_by_group")}
                                  for v in ans.get("plans",[])],
                           verification=ans.get("validation",{}),comparator=ans.get("comparator"))
                if kind in ("open","restricted"):
                    assert code==200 and ans["status"]=="OK" and ans["validation"]["recompute_ok"], (label,code,ans.get("error"))
                    assert len(ans["plans"])==3
                    assert len({tuple(sorted(v["unit_ids"])) for v in ans["plans"]})==3
                if label in ("ST-01","ST-02"):
                    code,impact,impact_ms=call(client,"allocation-impact",req,rank=1,result_request_id=raw["request_id"])
                    assert code==200 and impact["data"]["plan_unit_ids"]==ans["plans"][0]["unit_ids"]
                    row["impact"]={key:impact["data"][key] for key in ("baseline","scenario","affected_leg_count")}
                    row["impact"]["runtime_ms"]=impact_ms
                    replay=call(client,"replay",day=day,as_of_utc=cutoff,limit=100)[1]["data"]
                    flight=next(item for item in replay["items"] if item["status"]=="SCHEDULED")
                    code,fore,fore_ms=call(client,"forecast",{"day":day,"as_of_utc":cutoff,"leg_ids":[flight["leg_id"]]})
                    assert code==200
                    f=fore["data"]["forecasts"][0]
                    assert f["p_gt60_valid"] is True or f["p_dep_delay_gt60"] is None
                    row["forecast"]={key:f[key] for key in ("horizon","model_id","valid","p_gt60_valid")}
                    row["forecast"]["runtime_ms"]=fore_ms
            results.append(row)
            print(label,row["status"],row.get("unrestricted_candidates"),row["runtime_ms"],flush=True)
            (HERE/"historical_cases.json").write_text(json.dumps(results,indent=2),encoding="utf-8")
        assert [r["status"] for r in results]==["OK","OK","OK","OK","INFEASIBLE","ABSTAIN","ABSTAIN"]

if __name__=="__main__":
    exhaustive()
    run()



