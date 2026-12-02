import http.client
import json
from pathlib import Path
import socket
import tempfile
import threading
import unittest
from app import Server
from test_bot import snapshot

class HTTPFlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.server=Server(("127.0.0.1",0),self.tmp.name)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True)
        self.thread.start()
    def tearDown(self):
        self.server.shutdown();self.server.server_close();self.thread.join(timeout=3)
        self.server.controller.db.close();self.tmp.cleanup()
    def request(self,method,path,payload=None,token=True,origin=None):
        c=http.client.HTTPConnection("127.0.0.1",self.server.server_port,timeout=5)
        headers={"Content-Type":"application/json"}
        if token:headers["Authorization"]="Bearer "+self.server.token
        if origin:headers["Origin"]=origin
        c.request(method,path,None if payload is None else json.dumps(payload),headers)
        r=c.getresponse();body=r.read();status=r.status;h=r.getheaders();c.close()
        return status,body,h
    def test_application_entry_and_broker_roundtrip(self):
        self.assertEqual(self.request("GET","/",token=False)[0],401)
        status,body,_=self.request("GET","/")
        self.assertEqual(status,200);self.assertIn("Forex H1",body.decode())
        self.assertEqual(self.request("POST","/v1/poll",snapshot(),token=False)[0],401)
        self.assertEqual(self.request("POST","/api/config",{"mode":"demo"})[0],200)
        status,body,_=self.request("POST","/v1/poll",snapshot())
        self.assertEqual(status,200);self.assertTrue(body.startswith(b"OPEN|"))
        cid=body.decode().split("|")[1]
        snap=snapshot()
        snap["positions"]=[{"position_id":"42","ticket":"77","symbol":"EURUSD","mine":True,"has_stop":True,"risk":20,"command":cid}]
        snap["acks"]=[{"id":cid,"state":"OPEN","position_id":"42","volume":.01,"risk":20}]
        self.assertTrue(self.request("POST","/v1/poll",snap)[1].startswith(b"WAIT|"))
        status,body,_=self.request("GET","/api/status")
        view=json.loads(body);self.assertEqual(view["commands"][0]["state"],"OPEN")
        self.assertEqual(len(view["markets"]),1)
    def test_cookie_login_and_csrf(self):
        status,_,headers=self.request("GET","/?token="+self.server.token,token=False)
        self.assertEqual(status,303)
        cookie=dict(headers)["Set-Cookie"];self.assertIn("HttpOnly",cookie);self.assertIn("SameSite=Strict",cookie)
        self.assertEqual(self.request("POST","/api/config",{"mode":"live"},origin="https://other.example")[0],403)
    def test_malformed_payload_and_bounds(self):
        self.assertEqual(self.request("POST","/api/config",{"risk_percent":3.01})[0],400)
        self.assertEqual(self.request("POST","/v1/poll",{"version":1})[0],400)
        self.assertEqual(self.request("POST","/api/config",{"risk_percent":float("nan")})[0],400)
    def test_real_request_can_be_disarmed_without_losing_id(self):
        self.request("POST","/api/config",{"mode":"demo"})
        _,body,_=self.request("POST","/v1/poll",snapshot())
        cid=body.decode().split("|")[1]
        self.request("POST","/api/config",{"mode":"signals"})
        self.assertEqual(self.request("POST","/v1/poll",snapshot())[1].decode(),"RECONCILE|"+cid)

if __name__=="__main__":unittest.main()
