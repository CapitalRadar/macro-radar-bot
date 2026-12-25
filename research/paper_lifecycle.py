"""Paper-only lifecycle. Closed 15m candles; never of user's real positions.
Use stable event identifiers and last processed candle for idempotent replay.
No API keys, orders or notification code.
"""
from dataclasses import dataclass, field
import math
STEP=900000
FEE=.001
SLIP=.0005

@dataclass
class Scenario:
    symbol:str
    created:int
    low:float
    high:float
    stop:float
    targets:list
    expiry:int
    status:str="waiting"
    last:int=0
    entry:float|None=None
    next_target:int=0
    remaining:float=1.
    realized:float=0.
    warned:bool=False
    events:list=field(default_factory=list)
    def __post_init__(self):
        if not (0<self.stop<self.low<=self.high and self.targets and all(self.high<x for x in self.targets)
                and self.targets==sorted(set(self.targets)) and self.expiry>self.created):
            raise ValueError("invalid scenario")
    @property
    def key(self):return f"{self.symbol}:{self.created}"
    def event(self,kind,bar,**more):
        e=dict(id=f"{self.key}:{kind}:{bar.t+STEP}",symbol=self.symbol,event=kind,as_of=bar.t+STEP,**more)
        self.events.append(e);return e
    def exit(self,price,fraction):
        e=self.entry*(1+FEE)
        self.realized+=fraction*(price*(1-SLIP)*(1-FEE)-e)/e
        self.remaining=max(0,self.remaining-fraction)
    def update(self,bar,weak=False,trend_stronger=False):
        before=len(self.events);end=bar.t+STEP
        if end<=max(self.last,self.created) or self.status in ("cancelled","closed","expired"):return []
        if self.last and bar.t!=self.last:raise ValueError("cannot skip candles; replay missing history")
        self.last=end
        if self.status=="waiting":
            if bar.t>=self.created+4*STEP or end>=self.expiry:
                self.status="expired";self.event("ENTRY_EXPIRED",bar);return self.events[before:]
            if bar.l<=self.stop:
                self.status="cancelled";self.event("SCENARIO_CANCELLED",bar);return self.events[before:]
            # Conservative next candle open if in zone, otherwise upper edge if reached from above.
            price=bar.o if self.low<=bar.o<=self.high else self.high if bar.o>self.high and bar.l<=self.high else None
            if price is None:return []
            self.entry=price*(1+SLIP)
            if not self.stop<self.entry<self.targets[0]:
                self.status="cancelled";self.event("PRICE_INVALID",bar);return self.events[before:]
            self.status="open";self.event("PAPER_ENTRY_ZONE",bar,entry=self.entry)
        # Stop wins on ambiguity; if opened inside the bar don't assume an earlier high occurred after entry.
        if bar.l<=self.stop:
            price=min(bar.o,self.stop);self.exit(price,self.remaining);self.status="closed"
            self.event("STOP",bar,price=price,net_pct=100*self.realized);return self.events[before:]
        entered=any(e["event"]=="PAPER_ENTRY_ZONE" for e in self.events[before:])
        if not entered:
            while self.next_target<len(self.targets) and bar.h>=self.targets[self.next_target]:
                n=self.next_target;target=self.targets[n];fraction=self.remaining if n==len(self.targets)-1 else min(self.remaining,1/len(self.targets))
                self.exit(target,fraction);self.next_target+=1
                self.event(f"TP{n+1}",bar,price=target,fraction=fraction,remaining=self.remaining)
                if self.remaining<1e-8:
                    self.status="closed";self.event("ALL_TARGETS",bar,net_pct=100*self.realized);return self.events[before:]
                if n==0:
                    # after candle completes, fee/slippage-aware theoretical break-even
                    be=self.entry*(1+FEE)/((1-SLIP)*(1-FEE))
                    self.stop=max(self.stop,be)
                    self.event("BREAKEVEN_NEXT_BAR",bar,new_stop=self.stop)
        if weak and not self.warned:
            self.event("MOMENTUM_WEAK",bar);self.warned=True
        elif trend_stronger and self.warned:
            self.event("MOMENTUM_RECOVERED",bar);self.warned=False
        if end>=self.expiry:
            self.exit(bar.c,self.remaining);self.status="closed";self.event("TIME_EXIT",bar,net_pct=100*self.realized)
        return self.events[before:]

def self_test():
    from technical_v2 import Bar
    def b(i,o,h,l,c):return Bar(i*STEP,o,h,l,c,1000,10,500)
    s=Scenario("TEST",STEP,99,101,95,[105,110,115],10*STEP)
    assert s.update(b(1,100,107,99,102))[0]["event"]=="PAPER_ENTRY_ZONE"
    assert not s.update(b(1,100,107,99,102))
    e=s.update(b(2,102,106,101,105));assert [x["event"] for x in e]==["TP1","BREAKEVEN_NEXT_BAR"]
    assert s.stop>100
    e=s.update(b(3,105,116,99,110));assert e[-1]["event"]=="STOP" and s.status=="closed"
    x=Scenario("TEST",STEP,99,101,95,[105],10*STEP);assert x.update(b(1,100,107,94,105))[0]["event"]=="SCENARIO_CANCELLED"
    print("LIFECYCLE_TEST passed (duplicates, ambiguous bars, target, break-even, stop)")
if __name__=="__main__":self_test()
