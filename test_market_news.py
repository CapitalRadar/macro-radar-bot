"""Deterministic regression tests; never call network or send Telegram here."""
from datetime import datetime, timezone, timedelta
from html import escape
import unittest
from unittest.mock import patch
from market_news import (Article, parse_feed, select_articles, build_message,
                         outlook, visible_utf16)

NOW=datetime(2026,12,25,13,16,tzinfo=timezone.utc)

def rss_item(title, stamp, link):
    return "<item><title>"+escape(title)+"</title><link>"+escape(link)+"</link><pubDate>"+stamp+"</pubDate></item>"

class NewsTest(unittest.TestCase):
    def test_select_fresh_relevant_safe_and_dedup(self):
        items=[
            rss_item("Биткоин: свежие объёмы","Fri, 25 Dec 2026 12:00:00 GMT","https://bits.media/one/?utm=1"),
            rss_item("Биткоин: свежие объёмы","Fri, 25 Dec 2026 12:01:00 GMT","https://bits.media/two/"),
            rss_item("Биткоин: старый материал","Mon, 21 Dec 2026 12:00:00 GMT","https://bits.media/old"),
            rss_item("Биткоин: будущий материал","Sat, 26 Dec 2026 12:00:00 GMT","https://bits.media/future"),
            rss_item("Прогноз цены BTC","Fri, 25 Dec 2026 12:00:00 GMT","https://bits.media/promote"),
            rss_item("ETH: неверная ссылка","Fri, 25 Dec 2026 12:00:00 GMT","https://elsewhere.test/invalid"),
            rss_item("ETH: нет даты","","https://bits.media/no-date"),
            rss_item("ETF: <script> & тест","Fri, 25 Dec 2026 12:00:00 GMT","https://bits.media/three"),
        ]
        raw=("<rss><channel>"+"".join(items)+"</channel></rss>").encode()
        got=parse_feed(raw,"Bits.media","https://bits.media/rss2/",NOW)
        self.assertEqual(len(got),3)
        chosen=select_articles(got)
        self.assertEqual(len(chosen),2)
        quote={"price":1,"change":1,"low":0.8,"high":1.2}
        msg=build_message({"btc":quote,"eth":quote},"Тест рынка",chosen,["test"],lambda s:s,NOW)
        self.assertIn("https://bits.media/",msg)
        self.assertIn("&lt;script&gt;",msg)
        self.assertNotIn("<script>",msg)
        self.assertIn("25.12 17:00",msg)
        self.assertLessEqual(visible_utf16(msg),4096)

    def test_missing_data_and_message_limit(self):
        self.assertIn("оценка направления недоступна",outlook({}))
        self.assertIn("не помещается",build_message({},"x"*5000,[],[],lambda s:s,NOW))
        self.assertIn("Старые новости не подставляются",build_message({},"тест",[],[],lambda s:s,NOW))
        a=Article("BTC "+("🚀"*100),"https://bits.media/one/","Bits.media",NOW,"BTC и ETH",3)
        self.assertLessEqual(visible_utf16(build_message({},"x"*3500,[a],[],lambda s:s,NOW)),4096)

    def test_actual_market_quotes_and_preview_never_sends(self):
        import market_data
        with patch.object(market_data,"get") as get:
            get.return_value.json.return_value={
                "symbol":"ETHUSDT","lastPrice":"1234.5","priceChangePercent":"1.0",
                "lowPrice":"1200","highPrice":"1250",
                "closeTime":str(int(datetime.now(timezone.utc).timestamp()*1000))
            }
            q=market_data.binance("ETHUSDT")
            self.assertEqual(q["price"],1234.5)
            self.assertEqual(q["high"],1250)
            self.assertEqual(q["low"],1200)
        s={"btc":q,"eth":q,"ethbtc":q,"dxy":None,"yields":None,"dominance":None,"baskets":None}
        self.assertIn("ETH/USDT: 1,234.50",market_data.format_report(s))
        import app
        with patch.object(app,"snapshot",return_value=s), patch.object(app,"get_news",return_value=([],[])), patch.object(app.requests,"post",side_effect=AssertionError("network send forbidden")):
            msg=app.build_preview()
        self.assertIn("BTC/USDT",msg)
        self.assertIn("ETH/USDT",msg)
        self.assertLessEqual(visible_utf16(msg),4096)

if __name__=="__main__":
    unittest.main()
