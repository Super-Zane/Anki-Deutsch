import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from deutsch_studio.bridge import _task_route

class Routes(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home=Path(tmp.name)
        self.enterContext(patch.object(Path,"home",return_value=home))
        root=home/"Library/Application Support/Anki2"
        self.profile=root/"test"
        self.file=root/"addons21/b1_ai_coach/user_files/settings.json"
        self.file.parent.mkdir(parents=True)
        self.config={"enabled":True,"providers":{k:{"api_key":"test-"+k,"free_confirmed":True} for k in ("groq","zhipu","gemini")}}
        self.file.write_text(json.dumps(self.config))
        self.ai={"base_url":"https://api.groq.com/openai/v1","daily_limit":20,"monthly_limit":100}
    def test_dispatch(self):
        for task,service,host in [("generate","gemini","generativelanguage.googleapis.com"),("review_time","zhipu","open.bigmodel.cn"),("grade","groq","api.groq.com")]:
            cfg,key=_task_route(self.profile,self.ai,"test-groq",task)
            self.assertEqual(key,"test-"+service)
            self.assertTrue(cfg["base_url"].startswith("https://"+host+"/"))
            self.assertEqual((cfg["daily_limit"],cfg["monthly_limit"]),(20,100))
    def test_restrictions(self):
        for profile,ai,key in [(self.profile,self.ai,"other"),(self.profile,{"base_url":"https://other.invalid"},"test-groq"),(self.profile.parent,self.ai,"test-groq")]:
            self.assertEqual(_task_route(profile,ai,key,"generate"),(ai,key))
        self.config["providers"]["gemini"]["free_confirmed"]=False
        self.file.write_text(json.dumps(self.config))
        self.assertEqual(_task_route(self.profile,self.ai,"test-groq","generate"),(self.ai,"test-groq"))
