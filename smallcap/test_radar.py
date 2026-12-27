import contextlib
import io
import unittest
from unittest.mock import patch
from . import radar as r

NOW = r.dt.datetime(2026,12,27,12,tzinfo=r.UTC).timestamp()
START = int(NOW*1000)//r.DAY*r.DAY


def bars(rate=1):
    return [[START-i*r.DAY,1,1.2,.9,rate if i==1 else 1,1,START-(i-1)*r.DAY-1,
             999 if i==0 else (2 if i==1 else 1)] for i in range(31,-1,-1)]


def fake(k):
    if k.startswith('cg'):
        return [dict(id='project'+str(i),symbol='t'+str(i),market_cap=5e6,
                     market_cap_rank=i,current_price=1,name='Test',
                     last_updated='2026-12-27T12:00:00Z') for i in range(int(k[-1])*250-249,int(k[-1])*250+1)]
    if k=='info':
        return dict(symbols=[dict(symbol='T150USDT',status='TRADING',isSpotTradingAllowed=True,quoteAsset='USDT')])
    if k=='day':
        return [dict(symbol='T150USDT',quoteVolume=2e6,priceChangePercent=3,
                     lastPrice=1,closeTime=NOW*1000)]
    if k.startswith('data/'):
        return bars(1 if k=='data/BTCUSDT' else 1.05)
    if k=='books/T150USDT':
        return dict(bids=[[.999,8000]],asks=[[1.001,9000]])
    raise AssertionError(k)


class TestRadar(unittest.TestCase):
    def test_pipeline(self):
        snap=r.scan(fake,lambda:NOW)
        self.assertEqual(snap['counts']['range'],851)
        row,=snap['rows']
        self.assertAlmostEqual(row['rs'],5)
        self.assertEqual(row['ratio'],2)
        self.assertIn('нет данных',r.render(snap))
        self.assertLessEqual(row['score'],100)

    def test_no_incomplete_day(self):
        self.assertEqual(r.history(bars(),NOW)['ratio'],2)
        with self.assertRaises(ValueError):
            r.history(bars()[1:],NOW)

    def test_depth(self):
        d=r.depth(dict(bids=[[99.9,100],[97,100]],asks=[[100.1,100],[103,100]]),100)
        self.assertAlmostEqual(d['bids'],9990)
        self.assertAlmostEqual(d['asks'],10010)
        with self.assertRaises(ValueError):
            r.depth(dict(bids=[[102,1]],asks=[[101,1]]),100)

    def test_no_stale(self):
        with self.assertRaises(ValueError):
            r.scan(fake,lambda:NOW+3600)

    def test_ambiguous_symbol(self):
        def read(k):
            data=fake(k)
            if k=='cg3':
                data[0]['symbol']='t150'
            return data
        with self.assertRaises(ValueError):
            r.scan(read,lambda:NOW)

    def test_bad_books_do_not_generate_empty_report(self):
        with self.assertRaises(ValueError):
            r.scan(lambda k:{} if k.startswith('books/') else fake(k),lambda:NOW)

    def test_spike(self):
        self.assertEqual(r.momentum(dict(change=30),bars(),r.history(bars(),NOW),NOW),'spike')

    def test_thin(self):
        snap=r.scan(lambda k:dict(bids=[[.999,1]],asks=[[1.001,1]]) if k.startswith('books/') else fake(k),lambda:NOW)
        self.assertEqual(snap['rows'],[])
        self.assertIn('нет.',r.render(snap))

    @patch.dict(r.os.environ, BOT_TOKEN='test',CHAT_ID='test')
    @patch.object(r,'telegram')
    def test_delivery(self,tg):
        with r.tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            path=r.pathlib.Path(tmp)
            snap=r.scan(fake,lambda:NOW)
            r.publish(dict(snap,time=NOW-86400),path,True)
            r.publish(snap,path)
            tg.assert_not_called()
            r.publish(snap,path,True)
            r.publish(snap,path,True)
            tg.assert_called_once()
            self.assertIn('1 из 1',tg.call_args.args[0])


if __name__=='__main__':
    unittest.main()
