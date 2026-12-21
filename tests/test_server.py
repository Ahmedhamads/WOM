"""End-to-end checks against a real server. Run: python3 -m unittest discover tests"""
import json, os, shutil, subprocess, sys, tempfile, time, unittest, urllib.parse, urllib.request
ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, ROOT)
from tools.fake_client import FakeClient
from tools.smoke_session import call

class Base(unittest.TestCase):
    insecure = "0"
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.log = open(os.path.join(cls.tmp, "log"), "w+")
        env = dict(os.environ, WOM_DB=os.path.join(cls.tmp, "db"), WOM_PUBLIC_HOST="127.0.0.1",
                   WOM_HTTP_PORT="55481", SERVER_PORT="55481", WOM_TCP_PORT="21881",
                   WOM_INSECURE=cls.insecure)
        cls.proc = subprocess.Popen([sys.executable, "run.py"], cwd=ROOT, env=env,
                                    stdout=cls.log, stderr=cls.log)
        time.sleep(2)
    @classmethod
    def tearDownClass(cls):
        cls.proc.kill(); cls.proc.wait(); cls.log.close(); shutil.rmtree(cls.tmp)
    def post(self, path, **form):
        data = urllib.parse.urlencode(form).encode()
        return json.load(urllib.request.urlopen("http://127.0.0.1:55481" + path, data, timeout=5))

class Security(Base):
    def test_naming_an_id_is_not_enough(self):
        c = FakeClient("127.0.0.1", 21881)
        self.assertEqual(call(c, "authenticate", {"gameid": 1}, "authResponse")["resultCode"], 1)
        self.assertFalse(call(c, "chatAuthenticate", {"guid": 1})["success"])
    def test_real_login_chain(self):
        token = self.post("/ab/mobile/handshake", body="{}", sig="")["data"]["token"]
        data = self.post("/ab/mobile/authenticate", token=token)["data"]
        c = FakeClient("127.0.0.1", 21881)
        out = call(c, "authenticate", {"sig": data["sig"]}, "authResponse")
        self.assertNotEqual(out.get("resultCode"), 1)

class Gameplay(Base):
    insecure = "1"
    def test_every_message_without_crashing(self):
        from womserver import handlers, handlers2, handlers3, handlers4, handlers5, handlers6
        c = FakeClient("127.0.0.1", 21881)
        call(c, "authenticate", {"gameid": 1}, "authResponse")
        for name in sorted(handlers.HANDLERS):
            if name not in ("authenticate", "chatAuthenticate"):
                c.send(name, {}, 1); c.recv(1)
        time.sleep(1)
        self.log.seek(0)
        bad = [l for l in self.log if " ERROR " in l]
        self.assertEqual(bad, [])
