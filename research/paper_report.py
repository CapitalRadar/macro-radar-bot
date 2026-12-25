"""Daily virtual trade statistics, never an actual trading or buy recommendation."""
import argparse, datetime as dt, json, os, time, urllib.parse, urllib.request
import technical_v2 as v
START=int(dt.datetime(2026,12,25,7,tzinfo=dt.timezone.utc).timestamp()*1000)
STOP=START+30*v.DAY
LOCAL=dt.timezone(dt.timedelta(hours=5))

def summaries():
    end=min(int(time.time()*1000)//v.STEP*v.STEP,STOP)
    if end<=START or time.time()*1000>STOP+v.DAY:return None
    data,ff=v.load_window(START-35*v.DAY,end,v.CORE)
    now=dt.datetime.fromtimestamp(end/1000,LOCAL)
    begin=int(now.replace(hour=0,minute=0,second=0,microsecond=0).timestamp()*1000)
    lines=["📒 Статистика виртуальных спотовых сценариев","Не реальные сделки. Тест 6 монет, 1 позиция, не больше 2 входов/день.",f"Данные по {now:%d.%m %H:%M} (Челябинск)."]
    for mode,label in [("old","Базовый строгий алгоритм"),("old_guard","Защитный вариант (исследование)"),("v2","Расширенная версия (исследование)")]:
        trades,journal,pos=v.simulate(data,ff,START,end,mode,force_end=False)
        today=[t for t in trades if t["exit_time"]>=begin]
        total=v.statistics(trades,(end-START)/v.DAY)
        def fmt(t):
            r=v.statistics(t,1)
            if not t:return "0 закрытых"
            return f"{r['trades']} закрытых, средний результат {r['avg_net_pct']:+.2f}%"
        lines.extend(["",label,"Сегодня: "+fmt(today),"С начала теста: "+fmt(trades),
                      "Открытый виртуальный сценарий: "+(pos["symbol"] if pos else "нет")])
        if now.weekday()==6:
            week=[t for t in trades if t["exit_time"]>=end-7*v.DAY]
            lines.append("Последние 7 суток: "+fmt(week))
            if week:
                w=v.statistics(week,7)
                pf=w["profit_factor"]
                lines.append(f"Win rate {w['win_pct']:.0f}%; PF "+(f"{pf:.2f}" if pf is not None else "не определён"))
    lines.append("\nРезультаты после модельных расходов, не прогноз доходности.")
    return "\n".join(lines)

def send(msg):
    token=os.environ.get("BOT_TOKEN");chat=os.environ.get("CHAT_ID")
    if not token or not chat:raise RuntimeError("Telegram config missing")
    url="https://api.telegram.org/bot"+token+"/sendMessage"
    try:
        req=urllib.request.Request(url,data=urllib.parse.urlencode(dict(chat_id=chat,text=msg)).encode())
        with urllib.request.urlopen(req,timeout=20) as r:res=json.load(r)
        if not res.get("ok"):raise ValueError("rejected")
    except Exception:raise RuntimeError("Telegram paper report failed or unconfirmed; do not retry blindly") from None
    print("PAPER_REPORT_SENT")

if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("--send",action="store_true");a=p.parse_args()
    msg=summaries()
    if not msg:
        print("PAPER_REPORT_WAITING" if time.time()*1000<START+v.STEP else "PAPER_REPORT_WINDOW_ENDED");exit(0)
    print("PAPER_REPORT_PREVIEW\n"+msg)
    if a.send:send(msg)
