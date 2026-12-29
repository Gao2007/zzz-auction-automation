from auction_auto_actions import Label, Planner

p=Planner()
p.authorized=True
def label(text,x,y): return Label(text,x,y,0.99)
def rank(c): return c.get('score', 60), c.get('cap', 6500)
def choose(stage, labels=(), ctx=None, headline="", now=0, **state):
    return p.choose(dict(stage=stage, **state), dict(headline=headline,ev=dict(max_bid=2_000_000)),
                    ctx or {}, labels, rank, now)
clue=dict(next_bid=6500,cur_bid=5500,btn_enabled=True,text='随机显示1件藏品的完整信息。')
bid=choose("clue_bid",[label('6,500',1110,278)],clue_bids=[clue],round_num=1)
assert bid and bid.label=="竞拍线索 1" and bid.price_check==(1110,278)
assert choose("clue_bid",[label('6,500',1010,245)],clue_bids=[clue],round_num=1) is None
assert choose("clue_bid",[label('6,500',1110,278)],clue_bids=[dict(clue,cap=6499)],round_num=1) is None
assert choose("clue_bid",[label('6,600',1110,278)],clue_bids=[clue],round_num=1) is None
assert choose("clue_bid",[label('6,500',1110,278)],clue_bids=[dict(clue,leading=True)],round_num=1) is None
assert choose("clue_bid",[label('6,500',1110,278)],clue_bids=[dict(clue,score=0)],round_num=1) is None
lower=choose("clue_bid",[label('6,500',1110,278),label('2,500',1110,422)],
             clue_bids=[clue,dict(clue,next_bid=2500,cur_bid=1200,score=59)],round_num=1)
assert lower and lower.amount==2500
p.committed(bid, now=0)
assert choose("clue_bid",[label('6,500',1110,278)],clue_bids=[clue],round_num=1) is None
for stage in ('buy','rush','public','final_bid'):
    action=choose(stage,[label('线索',640,677)],ctx=dict(unsynced_bid_clue=True))
    assert action and action.label=='打开线索'
assert choose('public',[label('已有线索',1100,665)],ctx=dict(public_synced=False)).label=='打开线索'
assert choose('clue_log',[label('记录',775,53)],log_on_table_tab=True).label=='打开记录'
assert choose('clue_log',[label('×',1192,55)],clue_log=['已读']).label=='关闭线索'
assert choose('public',[label('继续',1100,665)],ctx=dict(public_synced=True),can_continue=True).label=='继续'

def final(timer,quota=5,top=250_000,preview=None,now=0):
    state=dict(bids=[top],bid_step=250_000,bid_quota=quota,timer=timer,final_can_raise=True)
    if preview is None:
        labels=[label("最低出价",875,667)]
    else:
        state.update(my_bid=preview,final_can_confirm=True)
        labels=[label("确认出价",1110,667),label(f"我的出价:{preview:,}",1015,466)]
    return choose("final_bid",labels,headline="可跟到",now=now,**state)
assert final(15) is None
assert final(9) is None
assert final(None) is None
minimum=final(8)
assert minimum and minimum.amount==500_000
p.committed(minimum, now=0)
assert final(7,preview=500_000,now=1) is None
assert final(5,preview=750_000,now=2) is None
confirm=final(5,preview=500_000,now=2)
assert confirm and confirm.label=='确认出价'
p.committed(confirm, now=2)
assert final(5,quota=4,top=500_000,now=5.9) is None
assert final(5,quota=2,top=500_000,now=6).label=='最低出价'
p.committed(final(5,quota=2,top=500_000,now=6), now=6)
assert final(5,quota=2,top=500_000,preview=750_000,now=7) is None
assert final(1,quota=2,top=500_000,preview=750_000,now=8) is None
assert final(3,quota=2,top=500_000,preview=750_000,now=8).label=='确认出价'
p.confirmed_count=5
assert final(2,quota=5,top=750_000,now=30) is None
print("Checked numeric clue price, cap, duplicate prevention, all clue-log phases, timing, reservation, cooldown and max attempts")
