import json, urllib.request, urllib.error, os
base=os.getenv('BOT_URL','http://localhost:8080')
def call(path, data=None):
    req=urllib.request.Request(base+'/v1/'+path, data=None if data is None else json.dumps(data).encode(),headers={'Content-Type':'application/json'})
    try:
        with urllib.request.urlopen(req) as r: return r.status,json.load(r)
    except urllib.error.HTTPError as e: return e.code,json.load(e)
def push(s,k,p,v=1): return call('context',dict(scope=s,context_id=k,version=v,payload=p,delivered_at='2026-04-26T10:00:00Z'))
c=json.load(open('dataset/categories/dentists.json')); m=json.load(open('dataset/merchants_seed.json'))['merchants'][0]; t=json.load(open('dataset/triggers_seed.json'))['triggers'][0]
assert call('healthz')[0]==200 and call('metadata')[0]==200
for s,k,p in [('category',c['slug'],c),('merchant',m['merchant_id'],m),('trigger',t['id'],t)]: assert push(s,k,p)[0]==200
assert push('category',c['slug'],c)[0]==409
assert push('category',c['slug'],c,2)[0]==200
b=dict(now='2026-04-26T10:35:00Z',available_triggers=[t['id']]); a=call('tick',b)[1]['actions'][0]; assert '124' in a['body']; assert call('tick',b)[1]['actions']==[]
r=dict(conversation_id=a['conversation_id'],merchant_id=m['merchant_id'],message='Yes, send the takeaway',turn_number=2); assert call('reply',r)[1]['action']=='send'; r.update(message='STOP',turn_number=3); assert call('reply',r)[1]['action']=='end'
print('PASS: five endpoints, version replacement, personalization, deduplication, reply and opt-out')
