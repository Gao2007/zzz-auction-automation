from types import SimpleNamespace
from unittest.mock import patch
import math
import ctypes
from auction_auto_actions import ActionTiming,Planner,Label,Action
from auction_overlay import latency_text,net_total
from auction_auto_runtime import Controller,WindowsClicks,cursor_path,Input

assert latency_text('2560x1440  364ms | 已记录')=='延迟 364 ms'
assert latency_text('2560x1440 4010 ms | 等待')=='延迟 4,010 ms'
assert latency_text('')=='延迟 —'
assert net_total([{'my_pnl':5500},{'my_pnl':-3200},{'my_pnl':'invalid'}])==2300
planner=Planner()
planner.authorized=True
tab=[Label('记录 5',765,50,.98),Label('表格',916,49,.97)]
def choose(state,labels=tab,ts=0):
 return planner.choose(state,{'headline':''},{},labels,None,now=ts)
table={'stage':'clue_log','log_on_table_tab':True}
open_record=choose(table)
assert open_record.label=='打开记录'
planner.committed(open_record,now=0)
assert choose(table,ts=.5) is None
retry_record=choose(table,ts=1.5)
assert retry_record.label=='打开记录' and retry_record.token!=open_record.token
planner.committed(retry_record,now=1.5)
assert choose({'stage':'clue_log'}) is None
page={'stage':'clue_log','clue_log':['已读取线索']}
esc=choose(page,[],2)
assert esc.key=='Esc' and esc.guard_points==((916,49),)
planner.committed(esc,now=2)
assert choose({'stage':'clue_log'},tab,2.4) is None
retry=choose(table,tab,3.5)
assert retry.key=='Esc' and retry.token!=esc.token
planner.committed(retry,now=3.5)
assert choose({'stage':'other'},[],4) is None
last=choose({'stage':'clue_log'},tab,5)
assert last.key=='Esc'
planner.committed(last,now=5)
assert choose(page,tab,8) is None
assert choose({'stage':'other'},[],9) is None
assert choose(page,tab,10) is None
choose({'stage':'rush'},[],11)
assert choose({'stage':'clue_log'},tab,12) is None
assert choose(page,tab,13).key=='Esc'

buy={'stage':'buy','round_num':2,'clues':[{'price':6000}]}
stale={'public_synced':False,'unsynced_bid_clue':True}
assert planner.purchase_context(buy,stale)=={'public_synced':True,'unsynced_bid_clue':False}
buy_labels=[Label('已有线索',1040,675,.99),Label('购买',1100,245,.99),Label('6,000',1000,245,.98)]
purchase=planner.choose(buy,{'headline':'建议买第 1 条（6，000）｜同步线索'},stale,buy_labels,None,now=14)
assert purchase and purchase.amount==6000 and purchase.label=='购买线索 1'
assert planner.purchase_context({**buy,'round_num':3},stale)==stale
assert ActionTiming().remaining(esc,14,14)==0

settlement=Planner()
settle={'stage':'settle','settle':{'won':False}}
next_label=[Label('下一步',644,590,.99)]
assert settlement.choose(settle,{},{},next_label,None,now=20) is None
advance=settlement.choose(settle,{},{},next_label,None,now=23)
assert advance and advance.label=='下一步'
settlement.committed(advance,now=23)
assert settlement.choose(settle,{},{},next_label,None,now=24) is None
assert settlement.choose(settle,{},{},next_label,None,now=25).token!=advance.token

controller=Controller(SimpleNamespace())
attempts=[]
clock=[100.]
def click_while_visible(*args,deadline,**kwargs):
 attempts.append((clock[0],deadline))
 return len(attempts)<2
controller.mouse=SimpleNamespace(click=click_while_visible)
closing=Planner()
with patch('auction_auto_runtime.monotonic',side_effect=lambda:clock[0]), \
     patch('auction_auto_runtime.sleep',side_effect=lambda seconds:clock.__setitem__(0,clock[0]+seconds)):
 controller.close_clue_page(closing,8,{},None,{},esc)
assert attempts==[(100.,101.8),(100.5,101.8)] and closing.clue_close_attempts==1

route,spacing=cursor_path((60,60),(880,660))
assert len(route)>5 and spacing>0 and route[-1]==(880,660)
assert any((x-60)*600!=(y-60)*820 for x,y in route[:-1])
ds=[math.dist(a,b) for a,b in zip([(60,60),*route],route)]
assert ds[0]<max(ds) and ds[-1]<max(ds)

rect=dict(left=0,top=0,width=1280,height=720)
mock=object.__new__(WindowsClicks)
mock.advisor=SimpleNamespace(client_rect=lambda h:rect)
mock.foreground=lambda h:True
mock.root_under=lambda x,y:8
mock.stop_pressed=lambda:False
mock.frame_matches=lambda *args,**kwargs:True
pos=[60,60]
sent=[]; moves=[]
def get_pos(pointer):
  pointer._obj.x,pointer._obj.y=pos
  return True
def set_pos(x,y):
  pos[:]=[x,y]; moves.append((x,y)); return True
def send(n,event,size):
  i=event._obj
  sent.append((i.type,i.keyboard.dwFlags if i.type==1 else i.mouse.dwFlags))
  assert size==ctypes.sizeof(Input)==40
  return 1
mock.user32=SimpleNamespace(GetAncestor=lambda h,v: h, GetAsyncKeyState=lambda v:0,
    GetCursorPos=get_pos,SetCursorPos=set_pos,SendInput=send)
img=SimpleNamespace(size=(1280,720),width=1280,height=720)
with patch('auction_auto_runtime.sleep') as key_hold:
 assert mock.click(8,rect,img,esc)
 key_hold.assert_called_once_with(.110)
assert not moves and sent==[(1,8),(1,10)]
sent.clear()
click=Action('放入仓库',755,554,(),guard_points=((580,405),))
assert mock.click(8,rect,img,click) and moves[-1]==(755,554) and sent==[(0,2),(0,4)]
sent.clear(); moves.clear(); pos[:]=[60,60]
mock.frame_matches=lambda *args,**kw: not kw.get('hover')
assert not mock.click(8,rect,img,click) and moves and not sent
mock.frame_matches=lambda *args,**kw:True
mock.stop_pressed=lambda: len(moves)>2
moves.clear(); pos[:]=[60,60]
assert not mock.click(8,rect,img,click) and 0<len(moves)<=3 and not sent
print('Latency, profit, clue Esc retries, smooth trajectory and cancellation tested.')
