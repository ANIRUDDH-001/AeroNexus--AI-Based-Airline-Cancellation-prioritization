import json
from pathlib import Path
from datetime import date
from collections import defaultdict
from aeronexus_data.store import CanonicalStore, BAD_TIMES

here=Path(__file__).parent
target=date(2025,12,5)
store=CanonicalStore(here.parents[2])
groups=defaultdict(list)
for row in store.day(target):
    if (row["movement_class"]=="operated" and row["reg"] and
        row["timestamp_quality"] not in BAD_TIMES and
        all(row[k] is not None for k in ("atd_utc","ata_utc","std_utc","sta_utc"))):
        groups[row["reg"]].append(row)
def mins(t):
    return (t.total_seconds())/60
for chain in groups.values():
    for a,b,c in zip(chain,chain[1:],chain[2:]):
        if a["arr"]!=b["dep"] or b["arr"]!=c["dep"]: continue
        turn=[mins(b["std_utc"]-a["sta_utc"]),mins(c["std_utc"]-b["sta_utc"])]
        arr=mins(a["ata_utc"]-a["sta_utc"])
        deps=[mins(x["atd_utc"]-x["std_utc"]) for x in (b,c)]
        if min(turn)>=20 and max(turn)<=120 and arr>=20 and min(deps)>=3 and max(deps)<arr:
            result={"day":str(target),"abstract_legs":["Leg A","Leg B","Leg C"],"first_arrival_delay":round(arr),
                    "next_departure_delays":[round(v) for v in deps],"scheduled_ground":[round(v) for v in turn],
                    "source_rows":[r["record_id"] for r in (a,b,c)],"basis":"observed as-operated retrospective sequence"}
            (here/"observed_rotation.json").write_text(json.dumps(result,indent=2))
            raise SystemExit(0)
raise SystemExit("No eligible observed chain")

