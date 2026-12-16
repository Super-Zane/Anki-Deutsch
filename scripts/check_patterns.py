import sqlite3,json,sys
from deutsch_studio.fields import adapt,_prep_pairs
db=sqlite3.connect("file:"+sys.argv[1]+"?mode=ro",uri=True)
total=0
for mid, in db.execute("select distinct mid from notes"):
 names=[r[0] for r in db.execute("select name from fields where ntid=? order by ord",(mid,))]
 if 'GrammarQuizData' not in names:continue
 for nid,fs in db.execute("select id,flds from notes where mid=?",(mid,)):
  n=dict(zip(names,fs.split(chr(31))))
  us=[u for u in adapt(n) if u["kind"]=="verb"]
  if not us:continue
  total+=1
  pairs={pair for f in json.loads(n["GrammarQuizData"] or '{}').get("fields",[]) if f["key"].startswith("fixed_pattern_") and f["key"].endswith("_preposition") for pair in _prep_pairs(f["answer"])}
  for u in us:
   f=u["fields"]
   pairs.difference_update((p,c) for p in f.get("prep",[]) for c in f.get("case",[]))
   for x in f.get('prep_case',[]):pairs.difference_update(_prep_pairs(x))
  if pairs:print(nid,n['Word'],sorted(pairs),[u['prompt'] for u in us])
print('checked',total)
