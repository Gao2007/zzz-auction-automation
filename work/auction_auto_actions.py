from dataclasses import dataclass
import re
from random import uniform
from time import monotonic
from auction_warehouse import NEXT as WAREHOUSE_NEXT

SIZE = (1280, 720)
SMALL_STEP = 250_000
FINAL_BID_COOLDOWN = 4
LATE_BID_SECONDS = 6
RESERVED_BID_SECONDS = 4
MIN_FINAL_SECONDS = 2
MAX_FINAL_BIDS = 5
DEFAULT_ACTION_INTERVAL = 0.65
CLUE_BID_JITTER = 0.30
CLUE_CARD = (155, 145)
CLUE_RECORD_TAB = (685, 16, 895, 114)
CLUE_PAGE_RETRY_SECONDS = 1.35
CLUE_PAGE_ATTEMPTS = 3
CLUE_CLOSE_RETRY_SECONDS = 0.50
CLUE_OPEN = (465, 611, 1180, 718)
CLUE_SHORT_BUTTON = (465, 611, 790, 718)
AUCTION_CLUE_NAMES = ("竞价", "加价", "出价", "竞拍", "拍卖")
REGIONS = {
    "lobby": (845, 520, 1275, 719),
    "match_found": (265, 400, 1030, 719),
    "settle": (430, 532, 850, 690),
    "clue_log": (680, 15, 1275, 185),
    "public": (460, 600, 1235, 719),
    "buy": (855, 145, 1240, 719),
    "clue_bid": (855, 145, 1240, 719),
    "rush": (780, 510, 1240, 719),
    "final_bid": (750, 630, 1220, 711),
}
FULL_OCR_REGIONS = (
    (100, 20, 1140, 145), (360, 80, 920, 560), (260, 280, 560, 540),
    (860, 485, 1265, 712), (736, 100, 1215, 660), (885, 155, 1205, 695),
    (890, 155, 1205, 695), (890, 155, 1195, 595), (780, 165, 1200, 695),
)
OFFSET_BY_SHAPE = {(x1-x0, y1-y0): (x0, y0) for x0, y0, x1, y1 in FULL_OCR_REGIONS}
BOTTOM_RIGHT = (900, 590, 1245, 719)
NUMBER = re.compile(r"[+＋]?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)")
BUY_PICK = re.compile(r"建议买第\s*(\d+)\s*条\s*[（(]([\d,，]+)[）)]")


def clean(text):
    return re.sub(r"\s+", "", text).replace("，", ",").replace("：", ":")


def amounts(text):
    return [int(t.group().lstrip("+＋").replace(",", "")) for t in NUMBER.finditer(text)]


@dataclass(frozen=True)
class Label:
    text: str
    x: int
    y: int
    confidence: float


@dataclass(frozen=True)
class Action:
    label: str
    x: int
    y: int
    token: tuple
    amount: int = 0
    price_check: tuple[int, int] | None = None
    key: str | None = None
    guard_points: tuple = ()


class ActionTiming:
    """Sample a wait once per action, then re-evaluate that action on fresh frames."""

    def __init__(self, draw=uniform):
        self.draw = draw
        self.reset()

    def reset(self):
        self.token = None
        self.ready_at = 0.0

    def remaining(self, action, now, last_action):
        if action.key == "Esc":
            self.reset()
            return 0.0
        if action.label.startswith("购买线索 "):
            bounds = (1.0, 3.0)
        elif action.label.startswith("竞拍线索 "):
            bounds = (DEFAULT_ACTION_INTERVAL - CLUE_BID_JITTER, DEFAULT_ACTION_INTERVAL + CLUE_BID_JITTER)
        else:
            self.reset()
            return max(0.0, last_action + DEFAULT_ACTION_INTERVAL - now)
        if action.token != self.token:
            self.token = action.token
            self.ready_at = now + self.draw(*bounds)
        return max(0.0, self.ready_at - now)


def ocr_labels(result, x0, y0):
    for box, label, score in result or ():
        if score >= 0.65:
            yield Label(clean(label), x0+round(sum(p[0] for p in box)/4),
                        y0+round(sum(p[1] for p in box)/4), float(score))


def in_region(label, region):
    left, top, right, bottom = region
    return left <= label.x <= right and top <= label.y <= bottom


def button(labels, names, region):
    choices = [label for label in labels if label.text in names and in_region(label, region)]
    if not choices:
        return None
    best = max(choices, key=lambda label: label.confidence)
    if any(abs(best.x-label.x)>30 or abs(best.y-label.y)>30 for label in choices):
        return None
    return best


def bid_number_button(labels, names, number, region):
    choices = [label for label in labels if in_region(label, region)
               and (label.text in names or (amounts(label.text) == [number]
                    and any(word in label.text for word in names)))]
    if not choices:
        return None
    best = max(choices, key=lambda label: label.confidence)
    if any(abs(best.x-label.x)>35 or abs(best.y-label.y)>28 for label in choices):
        return None
    return best


def bid_button_region(index):
    top, height = CLUE_CARD
    y = top + index * height
    return (1055, y+106, 1180, y+139)


def buy_button_region(index):
    y = 155 + index * 145
    return (900, y+55, 1225, y+144)


def clue_button(labels, price, index):
    left, y0, right, y1 = bid_button_region(index)
    controls = [label for label in labels if in_region(label, (left, y0, right, y1))
                and any(word in label.text for word in AUCTION_CLUE_NAMES)]
    if controls:
        control = max(controls, key=lambda label: label.confidence)
        embedded_price = amounts(control.text)
        if embedded_price:
            return (control, control) if embedded_price == [price] else (None, None)
        visible_price = [label for label in labels
                         if in_region(label, (940, y0, left-1, y1))
                         and abs(label.y-control.y) <= 16 and NUMBER.fullmatch(label.text)]
        if not visible_price or {tuple(amounts(label.text)) for label in visible_price} != {(price,)}:
            return None, None
        return control, max(visible_price, key=lambda label: label.confidence)
    numeric = [label for label in labels if in_region(label, (left, y0, right, y1))
               and NUMBER.fullmatch(label.text) and amounts(label.text) == [price]]
    hit = max(numeric, key=lambda label: label.confidence, default=None)
    return hit, hit


def needs_log(state, ctx, headline):
    stage = state["stage"]
    if stage not in {"public", "buy", "clue_bid", "rush", "final_bid"}:
        return False
    return bool((stage != "clue_bid" and ctx.get("unsynced_bid_clue")) or ("同步" in headline and "线索" in headline)
                or (stage == "public" and not ctx.get("public_synced")))


class Planner:
    def __init__(self):
        self.authorized = False
        self.stage = None
        self.last_click = None
        self.pending_quote = None
        self.confirmed_quote = 0
        self.confirmed_count = 0
        self.confirmed_at = None
        self.wait_reason = ""
        self.clue_bids_sent = set()
        self.warehouse_slots_sent = set()
        self.warehouse_submitted = False
        self.reward_click_at = None
        self.reward_attempts = 0
        self.rejection_click_at = None
        self.rejection_attempts = 0
        self.clue_close_at = None
        self.clue_close_attempts = 0
        self.clue_record_at = None
        self.clue_record_attempts = 0
        self.clue_was_read = False
        self.buy_synced_round = None
        self.settle_seen_at = None
        self.settle_next_at = None
        self.settle_next_attempts = 0

    def purchase_context(self, state, ctx):
        if state["stage"] != "buy":
            return ctx
        round_no = state.get("round_num", 0)
        if self.clue_was_read and self.stage in {"clue_log","other"}:
            self.buy_synced_round = round_no
        if self.buy_synced_round == round_no:
            return dict(ctx, public_synced=True, unsynced_bid_clue=False)
        return ctx

    def choose(self, state, advice, ctx, labels, clue_rank, now=None):
        ctx = self.purchase_context(state, ctx)
        stage = state["stage"]
        now = monotonic() if now is None else now
        self.wait_reason = ""
        headline = advice.get("headline", "")
        round_no = state.get("round_num", 0)
        if stage != self.stage:
            self.stage = stage
            self.last_click = None
            self.pending_quote = None
            if stage == "warehouse_pick":
                self.warehouse_slots_sent.clear()
                self.warehouse_submitted = False
            if stage not in {"reward_claim","other"}:
                self.reward_click_at = None
                self.reward_attempts = 0
            if stage not in {"bid_rejected","other"}:
                self.rejection_click_at = None
                self.rejection_attempts = 0
            if stage not in {"clue_log","other"}:
                self.clue_close_at = None
                self.clue_close_attempts = 0
                self.clue_record_at = None
                self.clue_record_attempts = 0
                self.clue_was_read = False
            if stage not in {"settle","other"}:
                self.settle_seen_at = self.settle_next_at = None
                self.settle_next_attempts = 0
            if stage in {"lobby", "matching", "match_found", "settle"}:
                self.confirmed_quote = 0
                self.confirmed_count = 0
                self.confirmed_at = None
                self.clue_bids_sent.clear()
                self.buy_synced_round = None
        if (ctx.get("vip_latched") or ctx.get("non_miyabi_latched")
                or state.get("lobby_tier") == "vip" or state.get("lobby_agent") == "general"):
            self.authorized = False
        if stage == "lobby":
            self.authorized = state.get("lobby_tier") == "mid" and state.get("lobby_agent") == "miyabi"
        in_warehouse = stage == "warehouse_pick"
        in_reward = stage == "reward_claim"
        dismissible = in_warehouse or in_reward or stage in {"bid_rejected","settle"}
        if (not self.authorized and not dismissible) or headline.startswith("🚫"):
            return None
        if dismissible and (ctx.get("vip_latched") or ctx.get("non_miyabi_latched")):
            return None

        def make(hit, tag, amount=0, price_label=None, key=None, guard_points=(), sequence=0):
            if hit:
                price_check = (price_label.x, price_label.y) if price_label else None
                token = (stage,round_no,tag,amount)
                if sequence:
                    token = (*token,sequence)
                action = Action(tag,hit.x,hit.y,token,amount,price_check,key,guard_points)
                if action.token != self.last_click:
                    return action
            return None

        if in_reward:
            if self.reward_attempts>=3:
                self.wait_reason = "奖励尚未关闭，请手动确认"
                return None
            if self.reward_click_at is not None and now-self.reward_click_at<1.35:
                self.wait_reason = "等待奖励弹窗关闭"
                return None
            return make(state.get("reward_confirm"),"确认竞拍硬币",guard_points=state["reward_guards"],
                        sequence=self.reward_attempts)

        if stage == "bid_rejected":
            if self.rejection_attempts>=3:
                self.wait_reason = "出价过低弹窗尚未关闭，请手动确认"
                return None
            if self.rejection_click_at is not None and now-self.rejection_click_at<1.35:
                self.wait_reason = "等待出价过低弹窗关闭"
                return None
            return make(state["rejection_confirm"],f"关闭{state['rejection_reason']}提示",guard_points=state["rejection_guards"],
                        sequence=self.rejection_attempts)

        if in_warehouse:
            current = state["warehouse_labels"]
            if self.warehouse_submitted:
                self.wait_reason = "已提交入库，等待页面更新"
                return None
            guards = ()
            if ctx.get("keep_red",True):
                if state.get("warehouse_uncertain"):
                    self.wait_reason = "请核对藏品品质或勾选状态"
                    return None
                cards = state.get("warehouse_red") or []
                for card in cards:
                    if not card["selected"]:
                        tag = f"勾选红色藏品 {card['row']}-{card['col']}"
                        self.wait_reason = "等待确认红色藏品已勾选"
                        if tag in self.warehouse_slots_sent:
                            return None
                        return make(Label("",card["x"],card["y"],1),tag)
                guards = tuple((card["x"],card["y"]) for card in cards)
            store = button(current,{"放入仓库","放入研究站仓库"},WAREHOUSE_NEXT)
            if store:
                return make(store,"放入仓库",guard_points=guards)
            if guards:
                self.wait_reason = "已勾选红色藏品，等待「放入仓库」"
                return None
            hit = button(current,{"下一步"},WAREHOUSE_NEXT)
            if not hit:
                self.wait_reason = "入库页等待识别「下一步」"
            return make(hit,"入库后继续")

        if stage == "lobby" and "匹配" in headline and not ctx.get("entering_room"):
            return make(button(labels, {"匹配", "开始匹配", "开始匹配50,000", "匹配50,000"}, BOTTOM_RIGHT), "匹配")
        if stage == "match_found" and not any((state.get("self_ready"), state.get("all_ready"), state.get("any_declined"), ctx.get("entering_room"), ctx.get("was_declined"))):
            return make(button(labels, {"准备", "确认准备"}, (420, 465, 995, 700)), "准备")
        if stage == "stage_popup" and "空白" in headline and state.get("popup_hint"):
            return make(Label("", 110, 100, 1), "关闭环节提示")
        if stage == "settle":
            if self.settle_seen_at is None:
                self.settle_seen_at = now
            if not ctx.get("settle_saved") and now-self.settle_seen_at < 3:
                self.wait_reason = "等待记录结算"
                return None
            if self.settle_next_attempts >= 3:
                self.wait_reason = "结算页未关闭，请手动点击下一步"
                return None
            if self.settle_next_at is not None and now-self.settle_next_at < 1.35:
                self.wait_reason = "等待结算页关闭"
                return None
            return make(button(labels, {"下一步"}, (500, 525, 780, 690)), "下一步",
                        sequence=self.settle_next_attempts)
        if stage == "clue_log":
            records = [l for l in labels if "记录" in l.text and in_region(l,CLUE_RECORD_TAB)]
            record_tab = max(records,key=lambda l:l.confidence,default=None)
            if not state.get("log_on_table_tab"):
                self.clue_was_read = self.clue_was_read or bool(
                    state.get("clue_log") or (ctx.get("public_synced") and not ctx.get("unsynced_bid_clue")))
            elif not self.clue_was_read:
                if self.clue_record_attempts >= CLUE_PAGE_ATTEMPTS:
                    self.wait_reason = "记录页未打开，请手动切换"
                    return None
                if self.clue_record_at is not None and now-self.clue_record_at < CLUE_PAGE_RETRY_SECONDS:
                    self.wait_reason = "等待记录页打开"
                    return None
                self.wait_reason = "等待识别记录页签"
                return make(record_tab,"打开记录",sequence=self.clue_record_attempts)
            if not self.clue_was_read:
                self.wait_reason = "等待读取线索"
                return None
            if self.clue_close_attempts >= CLUE_PAGE_ATTEMPTS:
                self.wait_reason = "线索已读，请按 Esc 关闭"
                return None
            if self.clue_close_at is not None and now-self.clue_close_at < CLUE_CLOSE_RETRY_SECONDS:
                self.wait_reason = "已按 Esc，等待线索页关闭"
                return None
            tab = record_tab
            if tab is None:
                # The upstream parser already recognized clue_log from the header.
                # Use the two visually stable tab areas as a second frame check.
                tab = Label("",765,49,1)
            self.wait_reason = "线索已读，正在关闭"
            return make(tab,"关闭线索",key="Esc",guard_points=((916,49),),
                        sequence=self.clue_close_attempts)

        if needs_log(state, ctx, headline) and not (stage == "buy" and self.buy_synced_round == round_no):
            self.wait_reason = "待同步：等待识别「线索」"
            hit = button(labels, {"已有线索", "查看线索", "已有线索记录"}, CLUE_OPEN)
            if hit is None:
                hit = button(labels, {"线索"}, CLUE_SHORT_BUTTON)
            return make(hit, "打开线索")
        if stage in ("public", "buy", "clue_bid", "rush"):
            if stage == "public" and ctx.get("public_synced") and state.get("can_continue"):
                return make(button(labels, {"继续"}, BOTTOM_RIGHT), "继续")
            if stage == "buy":
                pick = BUY_PICK.search(headline)
                if pick:
                    index, price = int(pick[1])-1, int(pick[2].replace(",", "").replace("，", ""))
                    clues = state.get("clues") or []
                    if 0 <= index < len(clues) and 0 < price <= 15_000:
                        clue = clues[index]
                        if clue.get("price") == price and not clue.get("bought"):
                            region = buy_button_region(index)
                            hit = bid_number_button(labels, {"购买"}, price, region)
                            visible_price = next((label for label in labels if hit and
                                amounts(label.text) == [price] and in_region(label, region) and abs(hit.y-label.y)<=30), None)
                            if visible_price:
                                return make(hit, f"购买线索 {index+1}", price, visible_price)
                if state.get("can_continue") and "继续" in headline and not pick:
                    return make(button(labels, {"继续"}, BOTTOM_RIGHT), "继续")
            if stage == "clue_bid":
                candidates = []
                for index, clue in enumerate(state.get("clue_bids") or []):
                    price = clue.get("next_bid")
                    current = clue.get("cur_bid") or 0
                    if not price or price <= current or not clue.get("btn_enabled") or clue.get("leading") or clue.get("closed"):
                        continue
                    if not clue.get("text"):
                        continue
                    score, cap = clue_rank(clue)
                    if 0 < price <= cap and score > .9*price/1000:
                        # Same cost penalty as the direct purchase recommendation.
                        candidates.append((score - .9*price/1000, -price, index, price))
                self.wait_reason = "没有低于上限的线索" if not candidates else "等待核对线索按钮金额"
                for _, _, index, price in sorted(candidates, reverse=True):
                    hit, price_label = clue_button(labels, price, index)
                    action = make(hit, f"竞拍线索 {index+1}", price, price_label)
                    if action and action.token not in self.clue_bids_sent:
                        return action
                return None
        if stage != "final_bid" or state.get("is_leading") or state.get("board_occluded"):
            return None
        ev = advice.get("ev") or {}
        bids = state.get("bids") or []
        reported_quota = state.get("bid_quota")
        timer = state.get("timer")
        if not bids or reported_quota is None or state.get("bid_step") != SMALL_STEP or state.get("bid_failed"):
            self.wait_reason = "等待可确认的报价"
            return None
        quota = min(reported_quota, MAX_FINAL_BIDS - self.confirmed_count)
        if quota <= 0:
            self.wait_reason = "出价次数已用完"
            return None
        cap = ev.get("max_bid") or 0
        desired = max(bids) + SMALL_STEP
        if not (self.confirmed_quote < desired <= cap):
            self.pending_quote = None
            self.wait_reason = "当前报价无需跟进或高于上限"
            return None
        confirm_after = LATE_BID_SECONDS if quota > 2 else RESERVED_BID_SECONDS
        if timer is None or timer > confirm_after + 2:
            self.wait_reason = f"等待末段跟价（剩 {quota} 次）"
            return None
        if timer < MIN_FINAL_SECONDS:
            self.wait_reason = "倒计时过短"
            return None
        if self.confirmed_at is not None and now-self.confirmed_at < FINAL_BID_COOLDOWN:
            self.wait_reason = "跟价冷却中"
            return None
        if self.pending_quote == desired and state.get("final_can_confirm") and state.get("my_bid") == desired:
            visible_price = next((label for label in labels if in_region(label, (860, 435, 1160, 490))
                                  and amounts(label.text) == [desired]), None)
            if visible_price:
                if timer > confirm_after:
                    self.wait_reason = f"待确认，保留出价次数（剩 {quota} 次）"
                    return None
                hit = button(labels, {"确认出价"}, (980, 638, 1215, 700))
                return make(hit, "确认出价", desired, visible_price)
        if state.get("final_can_raise") and "可跟到" in headline:
            return make(button(labels, {"最低出价"}, (765, 635, 980, 705)), "最低出价", desired)
        return None

    def committed(self, action, now=None):
        self.last_click = action.token
        if action.label == "确认竞拍硬币":
            self.reward_click_at = monotonic() if now is None else now
            self.reward_attempts += 1
        elif action.token[0] == "bid_rejected":
            self.rejection_click_at = monotonic() if now is None else now
            self.rejection_attempts += 1
        elif action.label == "关闭线索":
            self.clue_close_at = monotonic() if now is None else now
            self.clue_close_attempts += 1
        elif action.label == "打开记录":
            self.clue_record_at = monotonic() if now is None else now
            self.clue_record_attempts += 1
        elif action.label == "下一步" and action.token[0] == "settle":
            self.settle_next_at = monotonic() if now is None else now
            self.settle_next_attempts += 1
        elif action.label == "放入仓库":
            self.warehouse_submitted = True
        elif action.label.startswith("勾选红色藏品 "):
            self.warehouse_slots_sent.add(action.label)
        elif action.label.startswith("竞拍线索 "):
            self.clue_bids_sent.add(action.token)
        elif action.label == "最低出价":
            self.pending_quote = action.amount
        elif action.label == "确认出价":
            self.confirmed_quote = action.amount
            self.confirmed_count += 1
            self.confirmed_at = monotonic() if now is None else now
            self.pending_quote = None
