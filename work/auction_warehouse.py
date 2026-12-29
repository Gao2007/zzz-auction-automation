"""Read the winning bidder's research-warehouse selection dialog."""
HEADER = (310, 187, 970, 275)
FOOTER = (435, 524, 850, 584)
NEXT = (652, 534, 829, 581)
SLOTS_X = (404,492,580,668,756,843,930)
SLOTS_Y = (306,405)


def detect_image(img):
    """Return cropped screen metrics only when the dialog's visual layout matches."""
    import numpy as np

    norm = img if img.size == (1280,720) else img.resize((1280,720))
    rgb = np.asarray(norm.convert("RGB"), dtype=np.int16)
    banner = rgb[177:200,335:945]
    br,bg,bb = banner.transpose(2,0,1)
    gold = (br>100)&(br>bg+8)&(bg>bb+10)&(br<245)
    dark = rgb[287:294,338:940].max(axis=2)<63
    if gold.mean() < 0.7 or dark.mean() < 0.65:
        return None
    return norm,rgb


def red_fraction(strip):
    r,g,b = strip.transpose(2,0,1)
    return float(((r>118)&(r-g>38)&(r-b>34)&(g<r*0.67)&(b<r*0.72)).mean())


def slots(rgb):
    import numpy as np

    yy,xx = np.mgrid[-12:13,-12:13]
    radius = xx*xx+yy*yy
    rim = (radius>=75)&(radius<=144)
    middle = radius<=37
    cards = []
    uncertain = False
    for row,y0 in enumerate(SLOTS_Y,1):
        for col,x0 in enumerate(SLOTS_X,1):
            def ring_at(x,y):
                inset = rgb[y-12:y+13,x-12:x+13]
                r,g,b = inset.transpose(2,0,1)
                yellow = (r>145)&(g>120)&(b<105)&(r-b>80)&(g-b>75)
                green = (g>145)&(g-r>48)&(g-b>52)
                return float((yellow|green)[rim].mean()),inset,green

            x,y = x0,y0
            strength,inset,green = ring_at(x,y)
            if strength < 0.52:
                positions = [(i,j) for i in range(x0-5,x0+6,2) for j in range(y0-5,y0+6,2)]
                x,y = max(positions,key=lambda xy:ring_at(*xy)[0])
                strength,inset,green = ring_at(x,y)
            if strength < 0.34:
                tile = rgb[y0+11:y0+52,x0-53:x0-6]
                bright = tile.max(axis=2)
                chroma = bright-tile.min(axis=2)
                if ((bright>94)&(chroma>44)).mean() > 0.115:
                    uncertain = True
                continue
            strips = [
                rgb[y+11:y+47,x-58:x-49],
                rgb[y+17:y+46,x-4:x+5],
                rgb[y+45:y+54,x-55:x+4],
            ]
            fractions = sorted(red_fraction(strip) for strip in strips)
            red = fractions[1]>=0.42 and fractions[2]>=0.53
            if not red and fractions[1]>=0.24 and fractions[2]>=0.45:
                uncertain = True
            if red:
                mark = float((inset.max(axis=2)>124)[middle].mean())
                selected = bool(mark>=0.24 or green[rim].mean()>=0.44)
                if not selected and mark>0.10:
                    uncertain = True
                cards.append({"row":row,"col":col,"x":x,"y":y,"selected":selected})
    return cards,uncertain


def read_dialog(img, ocr, read_region):
    checked = detect_image(img)
    if checked is None:
        return None
    norm,rgb = checked
    headers = read_region(norm,ocr,"warehouse_pick",region=HEADER)
    header_text = "".join(entry.text for entry in headers)
    if "研究站仓库" not in header_text or not any(word in header_text for word in ("选择物品","放入研究站")):
        return None
    footer = read_region(norm,ocr,"warehouse_pick",region=FOOTER)
    red, uncertain = slots(rgb)
    return {
        "stage":"warehouse_pick", "round_num":0, "board":None, "board_occluded":True,
        "warehouse_red":red, "warehouse_uncertain":uncertain, "warehouse_labels":footer,
    }

REWARD_ROI = (520, 250, 767, 522)
REWARD_TITLE = (555, 262, 727, 304)
REWARD_COIN = (550, 402, 730, 438)
REWARD_AMOUNT = (558, 378, 725, 418)
REWARD_CONFIRM = (602, 465, 729, 509)


def in_box(label, region):
    x0,y0,x1,y1 = region
    return x0<=label.x<=x1 and y0<=label.y<=y1


def has_green_check(img, region):
    import numpy as np

    width,height = img.size
    icon_box = tuple(round(px*scale) for px,scale in
                     zip(region,(width/1280,height/720,width/1280,height/720)))
    icon = np.asarray(img.crop(icon_box).convert("RGB"),dtype=np.int16)
    red,green,blue = icon.transpose(2,0,1)
    return bool(icon.size and ((green>124)&(green-red>60)&(green-blue>49)).mean()>=0.09)


def read_coin_reward(img, ocr, read_region):
    """Identify the coin acknowledgement popup before accepting its Confirm button."""
    import numpy as np

    if not has_green_check(img,(550,470,588,505)):
        return None
    norm = img if img.size==(1280,720) else img.resize((1280,720))
    surround = np.asarray(norm.crop((485,255,800,451)).convert("RGB"))
    if (surround.max(axis=2)<95).mean()<0.70:
        return None
    labels = read_region(norm,ocr,"reward_claim",region=REWARD_ROI)
    title = next((l for l in labels if in_box(l,REWARD_TITLE) and l.text in {"获得","奖励获得"}),None)
    currency = next((l for l in labels if in_box(l,REWARD_COIN) and "竞拍硬币" in l.text),None)
    amount = next((l for l in labels if in_box(l,REWARD_AMOUNT) and l.text.replace(",","").isdigit()),None)
    confirm = next((l for l in labels if in_box(l,REWARD_CONFIRM) and l.text=="确认"),None)
    if not (title and currency and amount and confirm):
        return None
    return {
        "stage":"reward_claim", "round_num":0, "board":None, "board_occluded":True,
        "reward_amount":int(amount.text.replace(",","")), "reward_confirm":confirm,
        "reward_guards":((title.x,title.y),(currency.x,currency.y)),
    }


def read_bid_rejection(img, ocr, read_region):
    """Identify the stale-quote prompt without using buttons behind its overlay."""
    if not has_green_check(img,(550,402,584,437)):
        return None
    labels = read_region(img,ocr,"bid_rejected",region=(475,326,790,442))
    message = sorted((label for label in labels if in_box(label,(485,330,790,372))),
                     key=lambda label: label.x)
    signature = "".join(label.text for label in message).replace(",","")
    confirm = next((label for label in labels if in_box(label,(610,397,700,437))
                    and label.text in {"确定","确认"}),None)
    reasons = {
        "出价过低请按最新价格重新出价": "出价过低",
        "该竞拍条目已结束无法继续出价": "竞拍条目已结束",
    }
    if signature not in reasons or confirm is None:
        return None
    return {
        "stage":"bid_rejected", "round_num":0, "board":None, "board_occluded":True,
        "rejection_confirm":confirm, "rejection_reason":reasons[signature],
        "rejection_guards":tuple((label.x,label.y) for label in message),
    }
