"""Analyses added in revision.
S1 retrieval depth sweep, S2 confidence threshold sweep (ten corpora each),
S3 dependence-robust intervals for scenarios sharing artefacts,
S4 corpus-level paired tests, S5 Wilson intervals for the GPT-4.1 counts."""
import sys,json,math,random
from multiprocessing import Pool
import os
HERE=os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0,HERE)  # place this file in code/
import numpy as np
from scipy import stats
from build import build
from agents import failure_vector
from metrics import score_scenario,aggregate
from vocab import SUBJECTS,owner
import extra_systems as X
SEEDS=[20260902+1000*i for i in range(10)]; FV=failure_vector(.6)
def run(r,name,scen,base=5000,**kw):
    f={'b2f':lambda s,rng:X.b2f(r,s,FV,rng),'b4a':lambda s,rng:X.b4a(r,s,FV,rng)}.get(name) or (lambda s,rng:getattr(r,name)(s,FV,rng,**kw))
    rows=[score_scenario(s,f(s,random.Random(base+i))) for i,s in enumerate(scen)]
    return aggregate(rows),rows
KEY=['coverage','spurious_rate','attribution_rate','silent_wrong_answer_rate','escalation_precision','escalation_recall']
def corpus_job(seed):
    out=dict(seed=seed,k={},theta={},sys={})
    c,l,lat,ix,r=build(seed=seed,n_scenarios=400,k=24)
    for n in ['b2','b2f','b3','b3p','b4','b4a','b5']:
        a,_=run(r,n,c.scenarios); out['sys'][n]={k:a[k] for k in KEY}
    for k in [4,8,12,16,24,32,48]:
        r.k=k
        for ag in r.agents.values(): ag.k=k
        out['k'][k]={}
        for n,kw in [('b5',{}),('b2f',{}),('b3p',{}),('b5_noprobe',dict(rules_enabled=dict(probe=False)))]:
            a,_=run(r,n.split('_')[0],c.scenarios,**kw); out['k'][k][n]={q:a[q] for q in KEY}
    r.k=24
    for ag in r.agents.values(): ag.k=24
    orig={d:ag.draft for d,ag in r.agents.items()}
    for th in [0,.6,.7,.8,.9]:
        for d,ag in r.agents.items():
            def dr(*a,_o=orig[d],**kw):
                s,root,cl=_o(*a,**kw); return s,root,[x for x in cl if x['confidence']>=th]
            ag.draft=dr
        out['theta'][th]={}
        for n,kw in [('b5',{}),('b3p',{}),('b5_noprobe',dict(rules_enabled=dict(probe=False)))]:
            a,_=run(r,n.split('_')[0],c.scenarios,**kw); out['theta'][th][n]={q:a[q] for q in KEY}
    return out
def ms(v):
    v=np.array(v,float); return [round(v.mean(),3),round(stats.t.ppf(.975,len(v)-1)*v.std(ddof=1)/math.sqrt(len(v)),3)]
def wilson(x,n,z=1.959964):
    p=x/n;d=1+z*z/n;c=(p+z*z/2/n)/d;h=z*math.sqrt(p*(1-p)/n+z*z/4/n/n)/d;return [round(c-h,3),round(c+h,3)]
def dependence():
    c,l,lat,ix,r=build(seed=SEEDS[0],n_scenarios=400,k=24); S=c.scenarios
    arts=[]
    for s in S:
        z=set()
        for t in s['types']:
            for u in s['subjects']:
                if t in SUBJECTS[u]:
                    a=r.agents[owner(t)].probe(t,u,s['quarter'])
                    if a: z.add(a['artefact_id'])
        arts.append(z)
    A=np.array([[1.0 if (i==j or arts[i]&arts[j]) else 0.0 for j in range(400)] for i in range(400)])
    R={n:run(r,n,S)[1] for n in ['b5','b3p','b2f','b4a']}
    res=dict(mean_neighbours=round(A.sum(1).mean()-1,1),pairs_sharing=round((A.sum()-400)/(400*399),4))
    def iv(x,idx):
        x=np.array(x,float);e=x-x.mean();n=len(x);M=A[np.ix_(idx,idx)]
        naive=math.sqrt((e@e))/n; v=e@M@e/n/n; rob=math.sqrt(max(v,0)); se=max(rob,naive)
        return dict(mean=round(x.mean(),4),naive_se=round(naive,4),robust_se=round(rob,4),ci=[round(x.mean()-1.96*se,3),round(x.mean()+1.96*se,3)],p=float(2*stats.norm.sf(abs(x.mean())/se)) if se else None)
    allr=list(range(400)); need=[i for i in allr if S[i]['truth']['should_escalate']]; cov=[i for i in allr if S[i]['truth']['obligations']]
    res['b5_cov']=iv([R['b5'][i]['coverage'] for i in cov],cov)
    res['b5_spur']=iv([R['b5'][i]['spurious_rate'] for i in allr],allr)
    res['b5_silent']=iv([R['b5'][i]['silent_wrong_answer'] for i in need],need)
    for b in ['b3p','b2f','b4a']:
        res['d_cov_'+b]=iv([R['b5'][i]['coverage']-R[b][i]['coverage'] for i in cov],cov)
        res['d_spur_'+b]=iv([R['b5'][i]['spurious_rate']-R[b][i]['spurious_rate'] for i in allr],allr)
        res['d_silent_'+b]=iv([R['b5'][i]['silent_wrong_answer']-R[b][i]['silent_wrong_answer'] for i in need],need)
    return res
if __name__=='__main__':
    with Pool(2) as p: J=p.map(corpus_job,SEEDS,chunksize=1)
    out=dict(seeds=SEEDS,per_corpus=J)
    out['systems']={n:{q:ms([j['sys'][n][q] for j in J]) for q in KEY if J[0]['sys'][n][q] is not None} for n in J[0]['sys']}
    for g in ['k','theta']:
        out[g]={str(v):{n:{q:ms([j[g][v][n][q] for j in J]) for q in KEY if all(j[g][v][n][q] is not None for j in J)} for n in J[0][g][v]} for v in J[0][g]}
    out['paired']={b:{q:dict(diff=ms([j['sys']['b5'][q]-j['sys'][b][q] for j in J]),p=float(stats.ttest_1samp([j['sys']['b5'][q]-j['sys'][b][q] for j in J],0).pvalue)) for q in KEY[:4]} for b in ['b2f','b3p','b4a','b4','b3']}
    out['dependence']=dependence()
    out['wilson']={k:[x,n,round(x/n,3)]+wilson(x,n) for k,(x,n) in dict(silent_generated=(8,94),silent_prose=(7,94),recall_generated=(85,94),precision_generated=(85,88),b2f_silent_generated=(74,94),b2f_silent_prose=(73,94),b4a_silent_generated=(52,94),b6rp_silent=(42,94)).items()}
    json.dump(out,open(os.path.join(HERE,'..','results','revision_analyses.json'),'w'),indent=1)
    print(json.dumps({k:v for k,v in out.items() if k!='per_corpus'}))
