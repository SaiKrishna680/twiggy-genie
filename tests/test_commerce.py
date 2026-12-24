import os
import tempfile
import unittest
from pathlib import Path
from fastapi.testclient import TestClient
from backend.app.main import app
from backend.app.catalogue import catalogue, Profile, violations

class CommerceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client=TestClient(app)
        cls.client.__enter__()
    @classmethod
    def tearDownClass(cls):
        cls.client.__exit__(None,None,None)

    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.old=os.environ.get("TWIGGY_DB")
        os.environ["TWIGGY_DB"]=str(Path(self.tmp.name)/"test.db")
        from backend.app.commerce import init
        init()
        self.profile={"diet":"veg","allergens":["peanuts"],"city":"Bengaluru","budget":1000}
        self.headers=self.token()
        self.other=self.token()
        self.r,self.d=catalogue()
        self.safe=next(d for d in self.d.values() if not violations(Profile.model_validate(self.profile),d,self.r[d["restaurant_id"]]))
    def tearDown(self):
        if self.old is None:
            os.environ.pop("TWIGGY_DB",None)
        else:
            os.environ["TWIGGY_DB"]=self.old
        self.tmp.cleanup()
    def token(self):
        response=self.client.post("/api/eval/token",json=self.profile)
        self.assertEqual(response.status_code,200)
        return {"Authorization":"Bearer "+response.json()["token"]}
    def add(self,dish,quantity=1,headers=None,**options):
        return self.client.post("/api/cart/items",headers=headers or self.headers,json={"dish_id":dish["id"],"quantity":quantity,**options})
    def test_auth(self):
        self.assertEqual(self.client.get("/api/cart").status_code,401)
    def test_catalogue(self):
        self.assertEqual((len(self.r),len(self.d)),(120,3000))
        result=self.client.get("/api/restaurants",headers=self.headers).json()
        self.assertTrue(result)
        self.assertTrue(all("description" not in r for r in result))
    def test_allergen(self):
        bad=next(d for d in self.d.values() if d["veg_type"]=="veg" and "peanut" in d["allergens"] and self.r[d["restaurant_id"]]["city"]=="Bengaluru" and self.r[d["restaurant_id"]]["is_open"])
        self.assertEqual(self.add(bad).json()["error"],"ALLERGEN_VIOLATION")
        self.assertEqual(self.client.get("/api/cart",headers=self.headers).json()["items"],[])
    def test_diet(self):
        bad=next(d for d in self.d.values() if d["veg_type"]=="nonveg" and self.r[d["restaurant_id"]]["city"]=="Bengaluru" and self.r[d["restaurant_id"]]["is_open"])
        self.assertEqual(self.add(bad).json()["error"],"DIET_VIOLATION")
    def test_closed(self):
        bad=next(d for d in self.d.values() if self.r[d["restaurant_id"]]["city"]=="Bengaluru" and not self.r[d["restaurant_id"]]["is_open"])
        self.assertEqual(self.add(bad).json()["error"],"RESTAURANT_CLOSED")
    def test_budget_rollback(self):
        self.assertEqual(self.add(self.safe,100).json()["error"],"BUDGET_EXCEEDED")
        self.assertEqual(self.client.get("/api/cart",headers=self.headers).json()["total"],0)
    def test_confirmation_required(self):
        self.assertEqual(self.client.post("/api/orders",headers=self.headers,json={"confirmation_id":"fake"}).status_code,409)
    def test_checkout_replay_and_isolation(self):
        self.assertEqual(self.add(self.safe).status_code,200)
        self.assertEqual(self.client.get("/api/cart",headers=self.other).json()["total"],0)
        preview=self.client.post("/api/orders/preview",headers=self.headers,json={}).json()
        body={"confirmation_id":preview["confirmation_id"]}
        self.assertEqual(self.client.post("/api/orders",headers=self.other,json=body).status_code,409)
        placed=self.client.post("/api/orders",headers=self.headers,json=body)
        self.assertEqual(placed.status_code,200,placed.text)
        self.assertEqual(self.client.post("/api/orders",headers=self.headers,json=body).status_code,409)
        self.assertEqual(self.client.get("/api/orders/"+placed.json()["order_id"],headers=self.other).status_code,404)
    def test_stale_cart(self):
        self.add(self.safe)
        preview=self.client.post("/api/orders/preview",headers=self.headers,json={}).json()
        self.client.put("/api/cart/items",headers=self.headers,json={"dish_id":self.safe["id"],"quantity":0})
        result=self.client.post("/api/orders",headers=self.headers,json={"confirmation_id":preview["confirmation_id"]})
        self.assertEqual(result.json()["error"],"STALE_CONFIRMATION")
    def test_high_value(self):
        self.add(self.safe,100,allow_budget_override=True)
        preview=self.client.post("/api/orders/preview",headers=self.headers,json={}).json()
        self.assertTrue(preview["requires_additional_confirmation"])
        self.assertEqual(self.client.post("/api/orders",headers=self.headers,json={"confirmation_id":preview["confirmation_id"]}).json()["error"],"ADDITIONAL_CONFIRMATION_REQUIRED")

if __name__=="__main__":
    unittest.main()
