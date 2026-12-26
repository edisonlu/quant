import unittest
from decimal import Decimal as D
from unittest.mock import Mock, patch
from scripts import demo_v3 as v,coin_pool


class V3(unittest.TestCase):
    def setUp(self):
        self.f=dict(budget=30000,available=30000,cfg=v.DEFAULT,used=0,limit=1500)
        self.ins=dict(instId="BTC-USDT-SWAP",ctVal="0.01",lotSz="0.01",minSz="0.01",
                      tickSz="0.1",lever="100",maxMktSz="10000",maxLmtSz="10000")
        self.plan=dict(low=80000,high=100000,distance=1800,side=1)
        self.quote=dict(askPx="90000",bidPx="90000")
        self.snapshot=dict(support=89000,resistance=91000)

    def build(self):
        return v.build(self.ins,self.plan,self.snapshot,self.quote,
                       (self.f,D(".0005"),[dict(maxSz="10000",mmr=".004",maxLever="100")],"3"))

    def test_budget(self):
        t=self.build()
        self.assertEqual(t["leverage"],20)
        self.assertLessEqual(t["risk"],150)
        self.assertGreater(t["risk"],149)
        self.assertEqual(t["body"]["attachAlgoOrds"][0]["slTriggerPxType"],"mark")
        self.plan["tier"]="trial"
        self.assertLessEqual(self.build()["risk"],75)
        self.f["used"]=1450
        with self.assertRaises(v.RiskError): self.build()

    def test_structure_and_margin(self):
        self.snapshot["support"]=86000
        t=self.build()
        self.assertLess(t["stop"],86000)
        self.assertLess(t["leverage"],11)
        self.plan["side"]=-1
        self.assertGreater(self.build()["stop"],90000)
        self.f["available"]=1
        with self.assertRaises(v.RiskError): self.build()

    def test_config(self):
        for args in [dict(allocation=0),dict(total=.1),dict(leverage=20.1),dict(total=True),dict(risk=float("nan"))]:
            with self.assertRaises(v.RiskError):v.validate(dict(v.DEFAULT,**args))

    def test_no_slot_limit(self):
        rows={str(i):dict(tx=dict(v3=True,risk=10,margin=30)) for i in range(14)}
        rows["legacy"]=dict(tx=dict(body=dict(sz="2",px="100"),ct="1",stop=90))
        book=dict(policy="V3",coins=rows,funds=self.f)
        self.assertAlmostEqual(coin_pool.capacity(book),1339.74)

    def position(self):
        t=self.build()
        t.update(entry=90000,mark_high=97000)
        api=Mock(inst=self.ins["instId"])
        p=dict(markPx="94000",pos=t["body"]["sz"],liqPx="86000")
        legs=[dict(sz=p["pos"],side="sell",algoClOrdId=t["body"]["clOrdId"]+"S",slTriggerPx="88200",algoId="1")]
        return api,dict(tx=t,pos={}),p,legs

    def result(self,api,o,state,quantity):
        return dict(instId=api.inst,clOrdId=o["cid"],state=state,accFillSz=str(quantity),reduceOnly="true")

    @patch.object(v.ai,"write")
    @patch.object(v,"post")
    def test_limits_and_partial_cancel(self,post,write):
        api,row,p,legs=self.position()
        t=row["tx"]
        v.manage(api,{},row,p,legs)
        self.assertEqual([x.args[-1]["ordType"] for x in post.call_args_list],["limit","limit"])
        a,b=t["targets"]
        part=D(t["part"])
        p["pos"]=str(D(p["pos"])-1)
        api.get.side_effect=[[self.result(api,a,"partially_filled",1)],[self.result(api,b,"live",0)]]
        v.manage(api,{},row,p,legs)
        self.assertEqual(post.call_count,2)
        api.get.side_effect=[[self.result(api,a,"canceled",1)],[self.result(api,b,"live",0)]]
        v.manage(api,{},row,p,legs)
        self.assertEqual(D(post.call_args.args[-1]["sz"]),part-1)
        self.assertEqual(post.call_count,3)

    @patch.object(v.ai,"write")
    @patch.object(v,"post")
    def test_rejection_and_close(self,post,write):
        api,row,p,legs=self.position()
        t=row["tx"]
        post.side_effect=v.Rejected("51008")
        with self.assertRaises(v.Rejected):v.close_rest(api,{},t,D("3"))
        o=t["closer"]
        self.assertNotIn("cid",o)
        post.side_effect=None
        o["retry_at"]=0
        v.close_rest(api,{},t,D("3"))
        api.get.return_value=[self.result(api,o,"canceled","2")]
        v.close_rest(api,{},t,D("1"))
        self.assertEqual(post.call_args.args[-1]["sz"],"1")

    @patch.object(v.ai,"write")
    @patch.object(v,"post")
    def test_timeout(self,post,write):
        api,row,p,legs=self.position()
        post.side_effect=TimeoutError
        with self.assertRaises(TimeoutError): v.manage(api,{},row,p,legs)
        self.assertTrue(post.call_args.args[-1]["reduceOnly"])
        write.assert_called_once()
        a,b=row["tx"]["targets"]
        api.get.return_value=[self.result(api,a,"live",0)]
        post.side_effect=None
        v.manage(api,{},row,p,legs)
        self.assertEqual(post.call_count,2)
        self.assertNotEqual(a["cid"],b["cid"])

    @patch.object(v,"post")
    def test_breakeven_and_trail(self,post):
        api,row,p,legs=self.position()
        t=row["tx"]
        t["targets"]=[dict(done=t["part"]),{}]
        p["pos"]=str(D(p["pos"])-D(t["part"]))
        v.manage(api,{},row,p,legs)
        self.assertEqual(float(post.call_args.args[-1]["newSlTriggerPx"]),90000)
        t["targets"][1]["done"]=t["part"]
        t.update(stage=2,atr_at=v.time.time(),atr="1000")
        p.update(pos=str(D(p["pos"])-D(t["part"])),markPx="97000")
        v.manage(api,{},row,p,legs)
        self.assertEqual(float(post.call_args.args[-1]["newSlTriggerPx"]),95000)
        legs[0]["slTriggerPx"]="95000"
        t["atr"]="2000"
        v.manage(api,{},row,p,legs)
        self.assertEqual(post.call_count,2)

    @patch.object(v.ai,"write")
    @patch.object(v,"post")
    def test_v4_trim_restart_reprotect(self,post,write):
        from scripts import demo_v4
        api,row,p,legs=self.position()
        t=row["tx"]
        g=t["guard"]=dict(lot=".01",minimum=".01",request="half")
        v.manage(api,{},row,p,legs)
        order=g["order"]
        self.assertTrue(post.call_args.args[-1]["reduceOnly"])
        self.assertEqual(post.call_args.args[-1]["ordType"],"market")
        api.get.return_value=[self.result(api,order,"live","0")]
        v.manage(api,{},row,p,legs)
        self.assertEqual(post.call_count,1)
        api.get.return_value=[self.result(api,order,"filled",g["goal"])]
        with self.assertRaises(v.RiskError):
            v.manage(api,{},row,p,legs)
        p["pos"]=str(D(p["pos"])-D(g["goal"]))
        v.manage(api,{},row,p,legs)
        self.assertTrue(g["protected"])
        self.assertEqual(post.call_args.args[1],"trade/amend-algos")
        legs[0]["slTriggerPx"]=str(demo_v4.cost(t))
        with patch.object(demo_v4,"decide"):
            v.manage(api,{},row,p,legs)
        self.assertEqual(len(t["targets"]),2)
        self.assertLess(sum(D(o["amount"]) for o in t["targets"]),D(p["pos"]))

    @patch.object(v.ai,"write")
    @patch.object(v,"post")
    def test_v4_cancel_before_full(self,post,write):
        api,row,p,legs=self.position()
        t=row["tx"]
        t["guard"]=dict(lot=".01",minimum=".01",request="exit")
        o=dict(cid="abc",amount=t["part"])
        t["targets"]=[o,{}]
        api.get.side_effect=[[self.result(api,o,"live",0)],[dict(clOrdId="abc",reduceOnly=True)]]
        v.manage(api,{},row,p,legs)
        self.assertEqual(post.call_args.args[1],"trade/cancel-order")
        api.get.side_effect=[[self.result(api,o,"canceled",1)]]
        p["pos"]=str(D(p["pos"])-1)
        v.manage(api,{},row,p,legs)
        body=post.call_args.args[-1]
        self.assertTrue(body["reduceOnly"])
        self.assertEqual(D(body["sz"]),D(p["pos"]))

    def test_v4_gate(self):
        from scripts import demo_v4
        api,row,p,legs=self.position()
        t=row["tx"]
        g=t["guard"]=dict(lot=".01",minimum=".01")
        bars=[[100,101,99,100]]*19+[[100,100,95,96]]
        data=(bars,dict(spot={"15m":{"net":-5}},swap={"15m":{"net":-1}}),[-.01,-.02])
        with patch.object(demo_v4,"snapshot",return_value=data):
            with patch.object(v.time,"time",return_value=1201):
                demo_v4.decide(api,t)
                self.assertNotIn("request",g)
            with patch.object(v.time,"time",return_value=1570):
                demo_v4.decide(api,t)
        self.assertEqual(g["request"],"exit")
        t.update(side=-1)
        self.assertLess(demo_v4.cost(t),D(t["entry"]))

    def test_compare(self):
        x=dict(side=1,minute=0,entry=100,base=1,first=True,stage=0,prior=0,qty=1,fee=.0005)
        bad=x.copy()
        v.advance(bad,[0,100,105,95])
        self.assertTrue(bad["invalid"])
        v.advance(x,[0,100,101,100])
        v.advance(x,[60000,100,104,100])
        self.assertEqual(x["kind"],"tp")
        x.update(actual=1,actual_ex=1.1,closed=120000)
        self.assertGreater(v.summary([x,bad])["v2"],2)
        self.assertEqual(v.summary([x,bad])["n"],1)
