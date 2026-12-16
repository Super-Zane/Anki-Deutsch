import tempfile,unittest,json
from pathlib import Path
from scripts.day_review import event,send,packet
from deutsch_studio import timing,reports
from deutsch_studio.state import State
from deutsch_studio.notion import Notion
from test_notion import MockNotion
from test_timing import Clock
from deutsch_studio.provider import _prepare_time_review

class DailySync(unittest.TestCase):
    def test_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=State(tmp)
            clock=Clock()
            m=clock.meter(db)
            clock.spend(m,8300)
            mistake=dict(correct=False,given='die Unfalle',expected='die Unfälle',error='plural')
            m.finish(dict(valid=True,assisted=False,graded=dict(plural=mistake)))
            with db.transaction(write=False) as c:data=packet(c,m.day)
            self.assertEqual(data['words'][0]['rounds'][0]['mistakes'][0]['ms'],8300)
            request=reports.ai_request(reports.report(db,m.day))
            self.assertEqual(_prepare_time_review(request)[0]["words"][0]["mistakes"][0]["given"],"die Unfalle")
            server=MockNotion()
            client=Notion("fixture-only",opener=server)
            stage=event(data,"一次错答","遮住复数",True)
            final=event(data,"核对变音","对照复数")
            page=send(client,stage,Path(tmp)/"preview")
            self.assertEqual(send(client,final,Path(tmp)/"final"),page)
            self.assertEqual(send(client,final,Path(tmp)/"repeat"),page)
            self.assertEqual(server.created,1)
            with db.transaction() as c:
                timing.ungrade(c,m.token)
                self.assertIsNone(packet(c,m.day))
