from pathlib import Path
import json
from urllib.parse import urlencode
from urllib.request import Request, ProxyHandler, build_opener
from urllib.error import HTTPError
here=Path(__file__).parent
opener=build_opener(ProxyHandler({}))
api="http://127.0.0.1:8000/v1/"
console="http://127.0.0.1:3000/"
def request(url,body=None):
    opts={} if body is None else {"data":json.dumps(body).encode(),"headers":{"Content-Type":"application/json"}}
    with opener.open(Request(url,**opts),timeout=25) as f: return json.load(f)

rows=json.loads((here/"historical_cases.json").read_text())
r=next(r for r in rows if r["case"]=="ST-02")
a=request(api+"allocate",r["request"])
assert [p["objective"]["value"] for p in a["data"]["plans"]]==[450000,510000,510000]
impact=request(api+"allocation-impact?"+urlencode({"result_request_id":a["request_id"]}),r["request"])
assert impact["data"]["affected_leg_count"]==r["impact"]["affected_leg_count"]
r=next(r for r in rows if r["case"]=="ST-03")
a=request(api+"allocate",r["request"])
assert [p["objective"]["value"] for p in a["data"]["plans"]]==[630000,660000,690000]
day="2025-12-05"
flights=request(api+"flights?"+urlencode({"day":day,"search":"2108","limit":50}))["data"]["items"]
item=next(f for f in flights if f["origin"]=="LKO" and f["destination"]=="DEL" and f["departure_delay_min"]==317)
responses=[]
for time in ("00:00","06:00"):
    res=request(api+"forecast",{"day":day,"as_of_utc":f"{day}T{time}:00+05:30","leg_ids":[item["leg_id"]]})
    f=res["data"]["forecasts"][0]
    responses.append({k:f[k] for k in ("horizon","confidence","expected_dep_delay","dep_interval","model_id","p_gt60_valid")})
assert all(f["horizon"]=="H0" for f in responses)
assert abs(responses[1]["expected_dep_delay"]-responses[0]["expected_dep_delay"])<1
routes={}
for route in ("","operations","disruptions","api/v1/ready"):
    try:
        with opener.open(console+route,timeout=20) as f: routes["/"+route]={"status":f.status,"resolved":f.url}
    except HTTPError as err:
        routes["/"+route]={"status":err.code}
(here/"final_loopback_cases.json").write_text(json.dumps({"backup":"ST-02 passed", "comparison_case":"ST-03 passed",
  "h0_masked_case":{"observed_final_dep_delay":317,"forecasts":responses},"routes":routes},indent=2))
print("Alternate cases and H0 confidence replay passed.")

