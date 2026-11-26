"""Review-2 verification checks (E-020). RECOVERED from the session transcript; it was run inline
(heredoc) on 2026-11-25 and never saved under research/. Not re-run after recovery."""
import sys, numpy as np, pandas as pd
sys.path.insert(0,'research'); import opt_o1 as o
from ortools.sat.python import cp_model
L, fill = o.load()
print('lf_filled share by y:', L.groupby('y').lf_filled.mean().round(4).to_dict())
dsz = L.groupby(['date','dep']).agg(n=('y','size'), cs=('y','mean')).reset_index()
cl = dsz[dsz.cs >= 0.8]
print('== closed (>=80%) station-days:', len(cl), '| scheduled deps quantiles', cl.n.quantile([.25,.5,.75,.9]).to_dict())
print('closed station-days with n<=2:', int((cl.n<=2).sum()), ' n<=4:', int((cl.n<=4).sum()), ' n>=10:', int((cl.n>=10).sum()))
# forced cycles weighted: recompute via instances? approximate by cancelled cycles' destinations
# --- C1 discretionary rescoring
T = pd.read_parquet('experiments/C1v2_station_day_selection/test_scores.parquet'); T['date']=pd.to_datetime(T.date)
key = dsz.rename(columns={'dep':'arr','cs':'arr_cs','n':'arr_n'})
T = T.merge(key, on=['date','arr'], how='left')
T['to_closed'] = T.arr_cs.ge(0.8)
for floor in (0, 5):
    m = T.to_closed & T.arr_n.ge(floor)
    D = T[~m]
    g = D.groupby('gid').y.agg(['sum','size']); keep = g[(g['sum']>=1)&(g['sum']<g['size'])].index
    D = D[D.gid.isin(keep)]
    res = {}
    for s in ['s_random','s_hist_route','s_low_pax','lgb_rank','lgb_no_pax','lgb_no_pax_no_actype','lgb_no_actype','logreg','catboost','lgb_shuffled_control']:
        res[s] = round(np.mean([x.sort_values(s, ascending=False).head(int(x.y.sum())).y.mean() for _, x in D.groupby('gid')]),3)
    print(f'== C1 discretionary (drop legs to closed dest, floor n>={floor}); groups', D.gid.nunique(), 'base', round(D.groupby("gid").y.mean().mean(),3)); print(res)
# --- convexity + cycle-level binary model on sample
ds = sorted(L[L.y.eq(1)].date.unique()); rng = np.random.default_rng(1)
nonconvex = 0; tested = 0; mism = 0; cyc_tests = 0
for d in rng.choice(ds, 25, replace=False):
    Ca = o.cycles(L[L.date.eq(d)])
    for s, C in Ca.groupby('s'):
        C = C.reset_index(drop=True); act = (C.y_out.eq(1)&C.y_back.eq(1)).to_numpy(); K = int(act.sum())
        if K == 0 or K == len(C): continue
        P = o.SENS['default']; T_ = o.tables(C, P)
        for X, t in T_.items():
            tested += 1
            if np.any(np.diff(np.diff(t)) < -1e-6): nonconvex += 1
        if len(C) <= 300:
            cyc_tests += 1
            md = cp_model.CpModel(); x = [md.NewBoolVar(f'x{i}') for i in range(len(C))]; md.Add(sum(x) == K)
            obj = []
            for X, idx in C.groupby('X').groups.items():
                idx = list(idx); n = len(idx); t = T_[X]
                z = [md.NewBoolVar(f'z{X}{m}') for m in range(n+1)]; md.AddExactlyOne(z)
                md.Add(sum(x[i] for i in idx) == sum(m*z[m] for m in range(n+1)))
                base = o.BASE[int(C.loc[idx].is_int.max())]
                obj += [int(round(o.route_cost(m, C.f_out[idx[0]], base, P) + o.route_cost(m, C.f_back[idx[0]], base, P))) * z[m] for m in range(n+1)]
                obj += [int(round(P['FULL'] * C.lf_sum[i])) * x[i] for i in idx]
            md.Minimize(sum(obj)); sv = cp_model.CpSolver(); sv.parameters.max_time_in_seconds = 20; sv.parameters.num_workers = 4
            st = sv.Solve(md); _, gopt = o.greedy(T_, K)
            if abs(sv.ObjectiveValue() - gopt) > len(C) + 2 or sv.StatusName(st) != 'OPTIMAL': mism += 1
print('== convexity: destination tables tested', tested, 'non-convex', nonconvex)
print('== cycle-level binary CP-SAT vs greedy: instances', cyc_tests, 'mismatch/non-optimal', mism)
# --- Y/Z duplicates & ac_type coding
R = pd.read_parquet('data/canonical/legs_v1_1.parquet', columns=['date','flt','dep','svc_type','movement_class','is_final_movement','ac_type_planned','source_file'])
yz = R[R.svc_type.isin(['Y','Z']) & R.movement_class.eq('cancelled')]
jop = R[R.svc_type.eq('J') & R.movement_class.isin(['operated','diverted'])][['date','flt','dep']].drop_duplicates()
dup = yz.merge(jop, on=['date','flt','dep'])
print('== Y/Z cancelled rows', len(yz), 'sharing (date,flt,dep) with operated J:', len(dup))
c = R[R.movement_class.eq('cancelled')]
print('ac_type_planned top for cancelled by svc:'); print(c.groupby('svc_type').ac_type_planned.value_counts(normalize=True).round(3).groupby(level=0).head(4).to_string())
