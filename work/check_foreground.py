"""Foreground input and cloud window selection regression checks, without game input."""
from types import SimpleNamespace
from auction_cloud import GameWindows
from auction_auto_runtime import WindowsClicks

mock = GameWindows.__new__(GameWindows)
mock.callback = lambda f:f
mock.process_path = lambda h:'Zenless Zone Zero Cloud.exe'
mock.u = SimpleNamespace(
    IsWindowVisible=lambda h:True, IsIconic=lambda h:False,
    GetWindowTextLengthW=lambda h:5,
    GetWindowTextW=lambda h,buf,size:setattr(buf,'value','云·绝区零'),
    EnumWindows=lambda visit,p:[visit(h,p) for h in (1,2)],
    GetForegroundWindow=lambda:1,GetAncestor=lambda h,k:h,
    GetAsyncKeyState=lambda key:0)
assert mock.find(2)==(1,'云·绝区零','cloud')
mouse = WindowsClicks.__new__(WindowsClicks)
mouse.user32 = mock.u
assert mouse.foreground(1)
assert not mouse.foreground(2)
for key in (None,'Esc'):
    assert not mouse.click(2,None,None,SimpleNamespace(key=key))
    assert mouse.blocked_reason=='请将游戏切到前台'
mock.u.IsIconic=lambda h:True
assert mock.find()==(None,None,None) and mock.minimized
mock.u.IsWindowVisible=lambda h:False
assert mock.find()==(None,None,None) and not mock.minimized
mock.u.IsWindowVisible=lambda h:True
mock.u.IsIconic=lambda h:False
mock.u.GetForegroundWindow=lambda:2
assert mock.find(1)[0]==2 and not mock.minimized
assert mouse.foreground(2) and not mouse.foreground(1)
mock.u.GetAsyncKeyState=lambda key:-1
assert not mouse.click(2,None,None,None) and mouse.blocked_reason=="F8 已停止"
print("Foreground, focus loss, Esc, minimized/restored, cloud selection and F8 passed.")
