"""
台語常用詞辭典 23 大主題分類重建腳本（v3：整合 GitHub 開源台語辭庫與公視台語台新詞標籤）

修正重點：
1. 還原教育部 kautian.ods 原始「分類」欄位，並支援公視台語台新詞（210 標籤對映）、
   臺灣植物名彙、g0v 教育部增補詞與 nrchan 開源台語詞庫。
2. 獨立分出「⚽ 體育」與「📜 文藝」，清查並補強 MOE 未映射之原始分類
   （動物形體行為、資源礦物、科技工業、旅運設施、旅行、災禍、廢棄物、外來詞）。
3. 附錄專門處理：百家姓 → 其他；俗諺歇後語 → 言語；行政區／溪川／山脈／舊地名 → 地理；
   廟宇名 → 民俗＋建築；文教處所依館別精細分類；節氣 → 天氣＋時空；站名僅車站入建築。
4. 釋義關鍵字只比對每個義項的「詞頭說明」（前兩句），避免背景描述誤觸。
5. 無釋義詞依「詞尾中心語素＋嚴格黑名單」歸類，並防範單字多義詞誤入具體實物分類。
"""

import os
import sys
import re
import time
import zipfile
import sqlite3
import xml.etree.ElementTree as ET
from collections import defaultdict

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')

ODS_PATH = "../台語/kautian.ods"

# 主分類優先順序（具體實物 > 抽象）
CATEGORY_PRIMARY_PRIORITY = [
    "昆蟲", "魚類", "菜餚", "天氣", "天文", "植物", "動物", "身體",
    "服飾", "建築", "地理", "民俗", "心情", "飲食", "人生",
    "體育", "文藝", "器物", "社會", "時空", "動作", "狀態", "言語", "其他"
]

ODS_NS = {
    'table': 'urn:oasis:names:tc:opendocument:xmlns:table:1.0',
    'text': 'urn:oasis:names:tc:opendocument:xmlns:text:1.0',
    'office': 'urn:oasis:names:tc:opendocument:xmlns:office:1.0'
}


def _cell_val(c):
    txt = ''.join(p.text or '' for p in c.findall('.//text:p', ODS_NS)).strip()
    if not txt:
        val = c.attrib.get('{urn:oasis:names:tc:opendocument:xmlns:office:1.0}value')
        if val is not None:
            return str(int(float(val))) if val.replace('.', '', 1).isdigit() else str(val)
    return txt


def load_ods_tables(ods_path):
    with zipfile.ZipFile(ods_path, 'r') as z:
        with z.open('content.xml') as f:
            root = ET.parse(f).getroot()
    return {t.attrib.get('{urn:oasis:names:tc:opendocument:xmlns:table:1.0}name'): t
            for t in root.findall('.//table:table', ODS_NS)}


def restore_and_enrich(conn, ods_path=ODS_PATH):
    """
    1. 還原 words.category 為 ODS 原始分類（清除先前近反義詞跨義項繼承的污染）
    2. 只補「釋義」與「近義關聯」，不再繼承來源詞的分類
    """
    if not os.path.exists(ods_path):
        print(f"ODS file {ods_path} not found, skip restore/enrich.")
        return
    t0 = time.time()
    t_map = load_ods_tables(ods_path)
    c = conn.cursor()

    # --- 1. 還原原始分類 ---
    orig_cat = {}
    wt = t_map.get('詞目')
    if wt is not None:
        for r in wt.findall('.//table:table-row', ODS_NS)[1:]:
            vals = [_cell_val(x) for x in r.findall('.//table:table-cell', ODS_NS)]
            if vals and vals[0].isdigit():
                orig_cat[int(vals[0])] = vals[4].strip() if len(vals) > 4 else ''
    c.execute("SELECT id, category FROM words")
    restore_rows = [(orig_cat[wid], wid) for wid, cat in c.fetchall()
                    if wid in orig_cat and (cat or '') != orig_cat[wid]]
    c.executemany("UPDATE words SET category = ? WHERE id = ?", restore_rows)
    print(f"Restored original category for {len(restore_rows)} words.")

    # --- 2. 補釋義與近義關聯 ---
    y_to_entry = {}
    yt = t_map.get('義項')
    if yt is not None:
        for r in yt.findall('.//table:table-row', ODS_NS)[1:]:
            vals = [_cell_val(x) for x in r.findall('.//table:table-cell', ODS_NS)]
            if len(vals) >= 4 and vals[0].isdigit() and vals[1].isdigit():
                y_to_entry[int(vals[1])] = (int(vals[0]), vals[2].strip(), vals[3].strip())

    c.execute("SELECT id, word_type, hanji, pos, definition FROM words")
    words = {r[0]: {'type': r[1] or '', 'hanji': r[2] or '', 'pos': r[3] or '', 'def': r[4] or ''}
             for r in c.fetchall()}
    upd = defaultdict(lambda: {'defs': [], 'pos': set()})
    pairs = set()

    def add(dst, text, pos):
        if dst not in words:
            return
        if text and text not in upd[dst]['defs']:
            upd[dst]['defs'].append(text)
        for p in (pos or '').split('/'):
            if p.strip():
                upd[dst]['pos'].add(p.strip())

    def rows_of(name):
        t = t_map.get(name)
        if t is None:
            return []
        return [[_cell_val(x) for x in r.findall('.//table:table-cell', ODS_NS)]
                for r in t.findall('.//table:table-row', ODS_NS)[1:]]

    for vals in rows_of('義項tuì詞目近義'):
        if len(vals) >= 4 and vals[0].isdigit() and vals[3].isdigit():
            yid, src_h, defi, dst = int(vals[0]), vals[1].strip(), vals[2].strip(), int(vals[3])
            info = y_to_entry.get(yid)
            if info and info[0] != dst:
                pairs.update({(info[0], dst), (dst, info[0])})
            spos = info[1] if info else ''
            add(dst, f"({spos}) {defi}（同「{src_h}」）" if spos else f"{defi}（同「{src_h}」）", spos)

    for vals in rows_of('詞目tuì詞目近義'):
        if len(vals) >= 3 and vals[0].isdigit() and vals[2].isdigit():
            src, src_h, dst = int(vals[0]), vals[1].strip(), int(vals[2])
            if src != dst:
                pairs.update({(src, dst), (dst, src)})
            sw = words.get(src)
            if sw:
                d = sw['def']
                add(dst, f"{d}（同「{src_h}」）" if d else f"同「{src_h}」", sw['pos'])

    for vals in rows_of('義項tuì義項近義'):
        if len(vals) >= 4 and vals[0].isdigit() and vals[3].isdigit():
            a, b = y_to_entry.get(int(vals[0])), y_to_entry.get(int(vals[3]))
            if a and b and a[0] != b[0]:
                pairs.update({(a[0], b[0]), (b[0], a[0])})

    for vals in rows_of('義項tuì詞目反義'):
        if len(vals) >= 4 and vals[0].isdigit() and vals[3].isdigit():
            yid, src_h, defi, dst = int(vals[0]), vals[1].strip(), vals[2].strip(), int(vals[3])
            info = y_to_entry.get(yid)
            spos = info[1] if info else ''
            pre = f"({spos}) " if spos else ""
            add(dst, f"{pre}「{src_h}」之反義詞（原義：{defi}）", spos)

    rows = []
    for wid, u in upd.items():
        w = words[wid]
        d = w['def']
        if not d or d.startswith('【') or '（同「' in d or '之反義詞' in d:
            if u['defs']:
                d = '；'.join(u['defs'][:3])
        p = w['pos'] or '/'.join(sorted(u['pos']))
        if d != w['def'] or p != w['pos']:
            rows.append((d, p, wid))
    c.executemany("UPDATE words SET definition = ?, pos = ? WHERE id = ?", rows)

    c.execute("SELECT word_id, synonym_id FROM synonyms")
    pairs.update((a, b) for a, b in c.fetchall())
    c.execute("DELETE FROM synonyms")
    c.executemany("INSERT INTO synonyms (word_id, synonym_id) VALUES (?, ?)", list(pairs))
    conn.commit()
    print(f"Enriched {len(rows)} definitions, {len(pairs)} synonym links in {time.time()-t0:.1f}s.")


# =====================================================================
# 分類規則
# =====================================================================

# 具體、可靠的原始分類 → 主題
STRONG_RAW = {
    "昆蟲類": "昆蟲", "魚蝦海獸": "魚類",
    "禽類": "動物", "獸類": "動物", "爬蟲、兩棲類": "動物",
    "花草樹木": "植物", "蔬果作物": "植物", "植物形體、狀態": "植物",
    "氣候溫度": "天氣", "天文": "天文",
    "生理構造": "身體", "傷疾病痛": "身體", "醫療保健": "身體",
    "衣帽鞋襪": "服飾", "珠寶飾品": "服飾",
    "建築物、結構": "建築",
    "山脈": "地理", "河川": "地理", "海港": "地理", "舊地名": "地理",
    "神明、鬼怪、教派": "民俗", "神職、神巫、信徒": "民俗", "婚喪喜慶": "民俗", "廟宇": "民俗",
    "心理活動": "心情", "心理狀態": "心情",
    "宗族、家庭": "人生", "稱謂輩分": "人生", "性別、婚姻": "人生", "生養老死": "人生",
    "地位、身世、背景": "人生",
    "文學、藝術": "文藝", "戲劇、音樂": "文藝",
    "體育、運動": "體育",
    "生活用品": "器物", "生產工具": "器物", "飲食物具": "器物",
    "政治": "社會", "法律": "社會", "軍事": "社會", "商業": "社會", "軍公教業": "社會",
    "服務業及其他": "社會", "組織團體": "社會", "財務單位、活動": "社會", "外交": "社會",
    "人種、民族": "社會", "農林業": "社會", "漁牧業": "社會", "郵電、網路": "社會",
    "時間節令": "時空", "空間方位": "時空",
    "語言、文字、符號": "言語", "交際應酬": "言語", "詈語": "言語",
}

# 寬泛原始分類：只有在該詞沒有其他「具體主題」時才採用
WEAK_RAW = {
    "國家、社會、民眾": "社會", "錢財資產": "社會", "教育、學術": "社會",
    "地理": "地理", "自然現象": "天氣",
    "居住環境": None, "房屋租賃、搬遷": None, "道路、橋梁": None,
    "交通、運輸": None, "相關器具、活動": None,
    "食物、飲料、煙酒": "飲食", "飲食行為": "飲食", "其他動物": "動物",
}

THEMATIC = {"昆蟲", "魚類", "菜餚", "天氣", "天文", "植物", "動物", "身體", "服飾", "建築",
            "地理", "民俗", "心情", "飲食", "人生", "體育", "文藝", "器物", "社會", "時空", "言語"}

# 附錄地名分類（縣市行政區）與鐵路/捷運/輕軌站名路線區分
ADMIN_PLACE_RAW_RE = re.compile(r'(縣|市)$')
STATION_RAW_RE = re.compile(r'(幹線|支線|捷運|輕軌|鐵路|南迴線)')

# 原始分類誤標排除清單
RAW_ASTRONOMY_EXCLUDE = {"己", "山雺", "風", "透", "雪", "雲", "雲尪", "霆雷公", "時空", "放射線", "建交", "虹", "大氣", "夜景"}
RAW_INSECT_EXCLUDE = {"嗚", "拍摔", "無時閒", "無時恬", "躼跤的", "矮仔財", "矮仔猴", "矮仔", "矮仔鼓", "矮鼓丁", "細菌"}
RAW_SPORT_EXCLUDE = {"帆", "船", "作", "招", "拜候", "文武", "牽制", "扮公伙仔", "跳舞", "土風舞"}
RAW_SPORT_TOOL = {"球", "球桮", "球箠", "泅水箍仔", "韆鞦", "羽毛球", "籃球", "棒球", "排球", "網球", "撞球", "桌球"}
RAW_ENTERTAIN_TOYS = {"十八骰仔", "干樂", "天九牌", "水鴛鴦", "四色牌", "尪仔", "尪仔物", "尪仔標", "玲瑯鼓", "風吹", "風吹輪", "柴頭尪仔", "紙牌", "麻雀", "麻雀粒仔"}
RAW_ART_EXCLUDE = {
    "人物", "入場", "下山", "木魚", "嘓魚", "收音機", "底片", "瓷仔", "翕相機", "翕相館",
    "博物館", "墨水", "古董", "標本", "快門", "投影片", "攝影機", "徛票", "放送", "出土",
    "目錄", "志", "校對", "疏", "術", "替身", "註解", "話頭", "管", "聲", "螺", "號頭",
    "激骨話", "孽仔話", "孽畜仔話", "描述", "中文", "刊登", "圖形", "記載"
}
RAW_ART_TOOL_MOVE = {"木魚", "嘓魚", "收音機", "底片", "瓷仔", "翕相機", "快門", "投影片", "攝影機", "墨水", "古董"}
RAW_ENTERTAIN_EXCLUDE = {
    "上山", "拆票", "拆單", "門票", "入場券", "退票", "半票", "全票", "優待票", "驗票",
    "廣播", "媒體", "博覽會", "車展", "抽獎", "開獎", "明牌", "東", "東筊", "注", "做莊",
    "組頭", "硩落去", "筊", "筊岫", "筊東", "筊鬼", "筊間", "跋", "跋筊", "落注", "離手",
    "硩注", "開筊間", "整筊", "收集", "收藏", "踅街", "呼噓仔", "呼觱仔", "講笑", "講笑詼",
    "假期", "模仿", "下鄉", "風潮", "風行", "遊行", "熱火", "變速", "文武", "牽制",
    "交手", "激戰", "船", "帆", "流籠", "球鞋", "浮動", "魚餌", "蟧蜈車", "雞鵤仔車",
    "炮", "炮仔", "帆"
}
FESTIVAL_DEF_RE = re.compile(r'(節日|傳統節慶|誕辰|端午|中秋|重陽|元宵|清明|中元|普渡|除夕|過年|春節|拜拜|祭祀|牛郎、織女|七娘媽|做十六歲)')

# ----- 義項詞頭分類學標記（只看每個義項前兩句） -----
TAXO_INSECT = re.compile(r'(昆蟲名|昆蟲類|昆蟲的一種|昆蟲[。，,、]|甲蟲|環節動物|^(蚊子|蒼蠅|螞蟻|蟑螂|蝴蝶|蜻蜓|蟋蟀|螳螂|蟬|蜜蜂|蜘蛛|蜈蚣|蚯蚓|跳蚤|蝨子|螢火蟲|毛毛蟲|蚜蟲|蛾)|小蟲)')
TAXO_FISH = re.compile(r'(魚類|魚名|貝類|蝦類|蟹類|甲殼類|軟體動物|頭足類|淡水魚|海水魚|^(鯨魚|海豚|海龜|水母|海參|海膽|烏賊|章魚|蛤蜊|牡蠣|螃蟹|蝦子|鰻魚))')
TAXO_PLANT = re.compile(r'(植物名|植物。|草本|木本|喬木|灌木|藤本|蔓性|蕨類|禾本|蔬菜名|水果名|果樹|花卉|多年生|一年生|水生植物|菌類|瓜果類|根莖類|葉菜類|豆科|菊科|蘭科)')
TAXO_ANIMAL = re.compile(r'(哺乳動物|哺乳類|禽鳥|鳥類|鳥名|爬蟲類|爬蟲動物|兩棲類|家畜|家禽|獸名|動物名|蛞蝓|蝸牛|用肺呼吸|陸生)')
TAXO_BLOCK = re.compile(r'(做成的|料理|菜餚|加工|曬乾|醃製|罐頭|器具|工具|形狀像|外形像|樣子像|比喻|形容|戲稱|謔稱|罵人|玩具|遊戲|病名|疾病|藥材|器官|消化器|的一部分|部位|皺摺|羽毛上|附著於|飼養|飼料|肥料|肚子|懷有身孕|一片甲殼|食道|餵食|以餵|來餵|體表|組織|薄片|養殖.*池塘|養殖魚池)')

# ----- 寬泛釋義關鍵字（只用於沒有可靠原始分類的詞，且只看詞頭） -----
HEAD_KW = [
    ("天氣", re.compile(r'(天氣|氣候|氣溫|颱風|下雨|降雨|雷雨|陣雨|打雷|閃電|颳風|寒流|霜|下雪|大霧|晴天|陰天|梅雨|西北雨|乾旱|雨水|彩虹)'),
     re.compile(r'(衣|器|傘|病|比喻|形容人|心情|藥)')),
    ("天文", re.compile(r'(太陽|月亮|月球|星星|星宿|星座|銀河|彗星|流星|日蝕|月蝕|行星|宇宙)'),
     re.compile(r'(太陽雨|下雨|明星|歌星|眼睛|病|比喻|宗教|教義|信仰|節氣|公轉.*農業)')),
    ("地理", re.compile(r'(山脈|山峰|山嶺|山谷|河川|河流|溪流|湖泊|海洋|海岸|海灣|島嶼|平原|盆地|地形|港口|沙洲|沼澤)'),
     re.compile(r'(棲息|生長|生活在|分布|產於|魚|蟲|鳥|植物|船|動詞)')),
    ("建築", re.compile(r'(房屋|房子|建築物|屋頂|牆壁|門窗|廳堂|樓房|廟宇|寺廟|宮殿|亭子|庭院|橋梁)'),
     re.compile(r'(木工|工匠|搬|租|鄰居|蟲|植物|祭|拜|風水|遊戲)')),
    ("服飾", re.compile(r'(衣服|上衣|褲子|裙子|鞋子|襪子|帽子|服裝|首飾|耳環|戒指|項鍊|手鐲|頭巾|胸罩|圍裙|夾克|西裝|領帶|高跟鞋|內衣)'), re.compile(r'(紈褲)')),
    ("器物", re.compile(r'(器具|工具|用具|器皿|容器|家具|機器|車輛|船隻|刀具|樂器|巴士|公車|卡車|摩托車|汽車|計程車|瓦斯|汽油|電池|電梯|馬達|螺絲|水龍頭|打火機|麥克風)'),
     re.compile(r'(高等動物|人類|製造並使用工具|米粉)')),
    ("飲食", re.compile(r'(食物|食品|飲料|飲品|酒類|啤酒|咖啡|汽水|可樂|茶葉|調味料|佐料|零食|糖果|點心|小吃|菜餚|細米粉|米粉|乳酪|起司|奶油|沙拉|維他命|漢堡|三明治|冰淇淋|巧克力)'),
     re.compile(r'(香菸|菸草|器具|容器)')),
    ("身體", re.compile(r'(人體|身體|器官|消化器|食道|疾病|病症|症狀|傷口|五官|骨頭|皮膚|膝蓋|骨膜|皺紋|手腕|腕骨|關節|手與臂|手骨)'), None),
    ("心情", re.compile(r'(心情|情緒|心裡|心中|感到|害怕|生氣|高興|傷心|憂愁|思念|煩惱|喜歡|討厭|難過|歡喜|焦慮)'), None),
    ("人生", re.compile(r'(父親|母親|祖父|祖母|兒子|女兒|夫妻|丈夫|妻子|兄弟|姊妹|親戚|婚姻|結婚|嫁娶|出生|去世|老年|家庭|高等動物|人類|妯娌)'), None),
    ("言語", re.compile(r'(羅馬字|漢字|語言學|方言|拼寫|字母系統|俗語|諺語|歇後語)'), None),
    ("民俗", re.compile(r'(神明|祭拜|祭祀|拜拜|廟會|神像|鬼魂|習俗|民俗|過年|端午|中元|普渡|喪禮|婚禮|宗教|教義|祖靈)'), re.compile(r'(羅馬字|字母系統|拼寫)')),
    ("體育", re.compile(r'(運動項目|球類運動|游泳|田徑|武術|體操|拳術|賽跑|拳擊|高爾夫|壘球|棒球|排球|足球|籃球|網球|健身)'), re.compile(r'(眼球|地球)')),
    ("文藝", re.compile(r'(音樂|樂器|歌曲|戲劇|戲曲|歌仔戲|布袋戲|詩詞|文學|繪畫|書法|棋類|棋藝|小提琴|吉他|薩克斯風|鋼琴|皮影戲)'),
     re.compile(r'(略似|形狀像|多用於)')),
    ("社會", re.compile(r'(職業|行業|商人|官員|政府|法律|軍隊|學校|老師|學生|買賣|生意|公司|機關)'), None),
    ("時空", re.compile(r'(時間|時候|早上|晚上|夜晚|中午|季節|年代|方位|方向)'), None),
]

# ----- 菜餚判斷 -----
DISH_END = re.compile(r'(飯|糜|粥|麵|麵線|米粉|冬粉|粿|糕|餅|粽|湯圓|圓仔|湯|羹|丸|包|餃|扁食|卷|捲|香腸|米腸|粉腸|肉燥|肉脯|肉鬆|肉酥|肉乾|酥|豆花|豆腐|豆乾|油條|麻糍|麻粩|米粩|冰|仙草|愛玉|布丁|壽司|便當|煎|炒|滷|封|燉|鍋|爐|鴨|雞|點心|小吃|料理|菜|膏|凍|脯|鮓|醬)$')
DISH_HEAD = re.compile(r'(菜餚|小吃|點心|糕點|糕餅|湯品|羹湯|甜湯|甜點|米食|麵食|料理|一道菜|名菜|做成的(食品|食物|菜|點心)|製成的(食品|點心)|煮成|炒成|煎成|炸成|蒸熟|包餡|傳統食品)')
NOT_DISH = re.compile(r'^(米|白米|糙米|粟|秫米|麵粉|太白粉|番薯粉|糖|白糖|烏糖|冰糖|鹽|油|豬油|麻油|豆油|醬油|醋|味素|酒|燒酒|茶|茶米|水|滾水|冰塊|卵|雞卵|鴨卵|牛乳|肉|白肉|赤肉|肥肉|三層肉|茶包|冰角|冰箱|火鍋料|菜脯|鹹菜|菜頭|菜瓜|菜豆|菜股|菜園|菜籃|菜刀|菜櫥|菜單|菜店|菜蟲|菜市|菜砧|菜礤|菜鴨|菜底|冰山|鐵餅|粉餅|月餅店|餅店|藥丸|藥膏|藥粉|牙膏|雞母皮|雞胿|雞鵤仔車|鴨母|油鍋|火爐|香爐|風爐|烘爐|鼎爐|過爐|媽祖過爐|包飯|大腸|生腸|粉腸仔|豬腸仔|肝𦟪|烏魚鰾|乾|脯|配料|圓仔粞|粿粞|酺|粿酺|餅幼仔|麴|食飯會|冰水|豆餅|肉粽角|肉粽節|粉|鹼|封|包|配|醬)$')
NOT_DISH_HEAD = re.compile(r'(器具|容器|廚具|餐具|植物|蔬菜名|瓜果類|動物|禽鳥|哺乳|病|比喻|形容|罵人|藥|化妝|清潔|商店|店|攤|添加物|名詞後綴|料理方法|烹調法|細末|的地方|場所|廚房)')

# 菸草（不入飲食）
TOBACCO = re.compile(r'(香菸|紙菸|菸草|煙草|吸菸|抽菸|抽煙|戒菸|水煙|菸管|菸灰|菸嘴|煙蒂|菸癮|鴉片|大麻)')

# ----- 無釋義詞：詞尾中心語素 -----
SUFFIX_RULES = [
    ("昆蟲", re.compile(r'(蟲|蟻|蜂|蝶|蠅|蚊|蠓|蟬|蛾|蝨|蜘蛛|蜈蚣|蚯蚓|蟑螂|蟋蟀|螳螂|蜻蜓|塗蚓|烏蝛仔|冊龜仔|金龜)$'),
     re.compile(r'(寄生蟲|害蟲|米蟲|書蟲|懶蟲|可憐蟲|應聲蟲|跟屁蟲|蟲害)')),
    ("魚類", re.compile(r'(魚|蝦|蟹|蟳|鰻|蚵|蛤|蜆|螺|鯊|鯨|貝|海豚|海龜|海參|海膽|水母|章魚|烏賊|魷魚|花枝|小管)$'),
     re.compile(r'(魚丸|魚鬆|魚脯|木魚|鱷魚|釣魚|捕魚|掠魚|掠蝦|捕蝦|放魚|杯底毋通飼金魚|飛魚季|螺絲|陀螺|西螺|東螺|田螺車|寶貝|拷貝|干貝醬)')),
    ("植物", re.compile(r'(花|草|樹|竹|藤|蘭|菊|梅|蓮|荷|松|柏|榕|楓|椰|蕉|瓜|豆|筍|菇|菌|苗|葉|根|果|薑|蔥|蒜|芋|稻|麥|麻|桃|李|柑|柚|梨|棗|蔗|茶|樹欉|芋梗|地下莖|草芽|花藥)$'),
     re.compile(r'(煙花|火花|天花|目花|老花|豆花|雪花|浪花|水花|插花|繡花|印花|校花|交際花|花花|放花|開花|年花|燈花|麵花|蔥花|冬瓜糖|起草|草草|潦草|稿草|芟草|根根|樹根|結果|成果|效果|後果|如果|糖果|蘋果汁|果汁|果凍|紅豆湯|豆漿|豆腐|豆乾|茶|喝茶|泡茶|奶茶|紅茶|綠茶|下午茶|苦茶|喫茶|吃茶|食茶|茶葉|大麻|芝麻|麻麻|肉麻|發麻|麻煩|腦幹)')),
    ("動物", re.compile(r'(牛|馬|羊|豬|狗|貓|雞|鴨|鵝|鳥|雀|鴿|鷹|鶴|燕|鴉|虎|獅|豹|象|狼|狐|猴|鹿|兔|鼠|蛇|蛙|龜|鱉|熊|鷺|夜婆仔|鵝仔|牛犅仔)$'),
     re.compile(r'(鐵馬|木馬|竹馬|車馬|斑馬線|牛仔褲|吹牛|蝸牛|天牛|牽牛|金牛座|牛肉|豬肉|雞肉|鴨肉|雞卵|烤鴨|薑母鴨|鹹水鴨|火雞肉|紙老虎|壁虎|馬虎|海龜|烏龜車|鉛筆盒|老鼠會|滑鼠|雞婆|雞母皮|小鳥依人|菜鳥|老鳥|現象|印象|形象|對象|氣象|抽象|萬象|假象|表象|跡象|異象)')),
    ("天氣", re.compile(r'(雨|風|雷|電|霜|雪|霧|露|雹|颱|晴|寒流|天氣|氣候|氣溫|天氣圖)$'),
     re.compile(r'(電|風度|風格|作風|颱風眼|屏風|吹風|威風|中風|傷風|風風|看風|順風|放風|通風|兜風|風聲|冷氣|耳邊風|雷電|充電|停電|觸電|來電|電電|露露|揭露|暴露|敗露|洩露|透露|流露|顯露|曝露|雨衣|雨傘|雪櫃|旋風)')),
    ("天文", re.compile(r'(星|月亮|月娘|太陽|日頭|銀河|宇宙|月球|星座|彗星|參宿[一二三四五六七]?)$'),
     re.compile(r'(明星|歌星|影星|球星|救星|零星|壽星|福星|災星|童星|巨星|新星|衛星|火星塞|星星點點|猩猩|笑星|福祿壽星)')),
    ("地理", re.compile(r'(山|嶺|峰|河|溪|江|湖|海|洋|港|灣|島|嶼|潭|埤|圳|洲|原|谷|岸|崁|坑|田|埔|庄|村|鄉|鎮|都|城|半山腰|半球|西螺)$'),
     re.compile(r'(冰山|靠山|江山|下山|上山|收山|出山|人山|火山孝子|河蟹|海海|苦海|人海|腦海|血海|出海|航海|下海|跨海|環島|出港|入港|心田|丹田|油田|種田|查埔|鄉愁|故鄉|老鄉|同鄉|返鄉|下鄉|都市|首都|京都|大都|都會|都是|全都|城府|長城|進城|攻城|傾城|原原|原本|原因|原來|原則|原諒|原理|原始|高原反應|谷底|山谷回音|岸然|上岸|靠岸|坑人|挖坑)')),
    ("菜餚", DISH_END, re.compile(r'(鐵餅|粉餅|冰山|冰箱|冰冷|冰角|冰凍|冷凍|解凍|結凍|急凍|乾冰|溜冰|滑冰|冰雪|湯匙|熱湯|喝湯|食閒飯|茶包|紅包|錢包|皮包|背包|書包|包包|打包|承包|外包|發包|紙包|麵包車|包裹|菜鳥|菜市|菜刀|菜底|鍋爐|火爐|香爐|過爐|鍋子|火鍋料|雞|鴨|醬|醬油|果醬|膏藥|牙膏|藥膏|炒作|炒股|炒地皮|炒魷魚|煎熬|封面|封信|密封|信封|查封|捲髮|試捲|考捲|膠捲|席捲|捲入|丸子頭|藥丸|彈丸|脯|酥麻|點心思|小吃店|料理店)')),
    ("飲食", re.compile(r'(酒|茶|汁|乳|奶|咖啡|飲料|可樂|汽水|啤酒|米|麥|鹽|糖|醋|醬|醬油|麻油|味素|調味料|佐料|味噌)$'),
     re.compile(r'(酒窟|酒窩|喝酒|醉酒|敬酒|戒酒|陪酒|奶奶|乳房|母乳期|米酒頭|蝦米|開洋|玉米田|糖尿|糖衣|茶几|茶壺|茶杯|喫茶店|奶嘴|奶瓶|鹽酸|鹽水|硫酸鹽|發包)')),
    ("建築", re.compile(r'(厝|屋|樓|廳|亭|廟|寺|宮|堂|院|館|塔|橋|牆|壁|窗|門|閣|殿|棧|埕|房|厝宅|大樓|公寓|別墅|宿舍|倉庫|車站|機場|事務所)$'),
     re.compile(r'(又閣|內閣|閣下|部門|專門|法門|嗓門|肛門|氣門|後門|走後門|入門|出門|開門|關門|鎖門|門門|熱門|冷門|冷門貨|油門|車門|快門|閘門|竅門|命門|豪門|名門|佛門|空門|衙門|心房|乳房|票房|廚房|新房|洞房|藥房|帳房|私房|子宮|迷宮|後宮|東宮|南宮|跳樓|上樓|下樓|碰壁|隔壁|面壁|峭壁|絕壁|戈壁|窗口|天窗|同窗|學院|法院|醫院|議院|劇院|戲院|教堂|天堂|課堂|禮堂|佛堂|靈堂|祠堂|廳長|局長|館長|院長|堂兄|堂弟|堂姊|堂妹|過橋|搭橋|鼻橋|天橋下|休館)')),
    ("服飾", re.compile(r'(衫|褲|裙|鞋|襪|帽|巾|襖|袍|袖|領帶|手套|圍巾|戒指|耳環|項鍊|手環|手鐲|首飾|髮夾|皮帶|腰帶|旗袍|西裝|制服|外套|背心|內衣|雨衣|奶罩)$'),
     re.compile(r'(毛巾|抹布|手巾|面巾|桌巾|餐巾|頭帽|戴帽|扣帽子|穿鞋|拖鞋族|領袖|衣衫襤褸)')),
    ("身體", re.compile(r'(病|症|痛|傷|瘡|癌|炎|疹|頭|目|耳|鼻|喙|嘴|舌|齒|牙|面|臉|頸|肩|手|掌|指|腕|胸|腹|肚|腰|腿|跤|骨|血|皮|毛|髮|肝|肺|胃|腸|腎|心臟|眼睛|眼|藥|骨膜)$'),
     re.compile(r'(日頭|石頭|頭頭|饅頭|芋頭|菜頭|蒜頭|碼頭|街頭|山頭|源頭|鐘頭|念頭|苦頭|甜頭|派頭|噱頭|老頭|開頭|起頭|盡頭|龍頭|車頭|船頭|埠頭|橋頭|角頭|頭目|題目|節目|項目|目目|科目|數目|名目|面目|耳目|要目|條目|目錄|木耳|銀耳|鼻鼻|喙鼻|黃牙|象牙|月牙|牙刷|牙膏|表面|畫面|路面|桌面|版面|場面|全面|片面|方面|層面|介面|麵|對面|地面|水面|檯面|局面|裡面|外面|上面|下面|前面|後面|手手|水手|高手|好手|老手|新手|對手|助手|兇手|歌手|選手|國手|射手|扒手|樂手|鼓手|琴手|吉他手|槍手|車手|捕手|投手|殺手|旗手|舵手|人手|插手|動手|著手|分手|拿手|順手|一手|二手|指指|手指甲|戒指|開胸|心腹|酒肚|吃骨|排骨|骨董|血汗|輸血|心血|熱血|冷血|皮皮|表皮|樹皮|地皮|書皮|陳皮|頑皮|調皮|俏皮|毛毛|羽毛|眉毛|寒毛|花藥|藥頭|彈藥|火藥|炸藥|農藥|毒藥|藥藥|製藥|中藥行|西藥房|傷心|悲傷|憂傷|感傷|哀傷|損傷|中傷|心痛|悲痛|哀痛|頭痛人物)')),
    ("體育", re.compile(r'(球|泳|泅|拳|劍道|柔道|跆拳道|合氣道|田徑|體操|賽跑|馬拉松|奧運|亞運|運動會|全壘打|安打|投手|捕手|選手|國手|隊友|跳床|飛盤|飛行傘|心肺耐力)$'),
     re.compile(r'(眼球|地球|半球|北半球|南半球|東半球|西半球|氣球|血球|電燈泡|月球|琉球|雪球|煤球|棉球|肉球|魚丸)')),
    ("文藝", re.compile(r'(歌|曲|戲|詩|詞|畫|琴|鼓|鑼|笛|簫|琵琶|二胡|棋|牌|舞|樂|劇|書法|小說|文學|樂手|鼓手|琴手|歌仔|畫布)$'),
     re.compile(r'(計畫|規畫|策畫|企畫|比畫|刻畫|畫畫|彎曲|委曲|歪曲|扭曲|曲曲|調調|同音詞|用字遣詞|門牌|招牌|車牌|名牌|品牌|廠牌|紅牌|正牌|王牌|金牌|銀牌|銅牌|獎牌|牌牌|攤牌|老牌|明牌|快樂|歡樂|娛樂|享樂|樂樂|音樂系|詞彙|台詞|致詞|歌詞|代名詞|土風舞)')),
    ("器物", re.compile(r'(車|船|舟|機|刀|劍|斧|鋸|錘|釘|針|桌|椅|床|櫥|櫃|箱|籠|籃|桶|盆|碗|盤|杯|壺|鼎|灶|燈|扇|傘|鎖|鐘|錶|鏡|梳|筆|紙|尺|秤|繩|索|網|袋|瓶|罐|甕|缸|爐|鍋|匙|箸|筷|鏈|輪|帆|器|具|儀|架|台|墊|枕|被|蓆|簿|氣門)$'),
     re.compile(r'(坐車|搭車|開車|騎車|塞車|暈車|堵車|下車|上車|飛機場|心機|危機|轉機|時機|生機|動機|商機|司機|手機殼|投機|殺機|玄機|契機|有機|無機|隨機|專機|班機|戰機|乘機|伺機|天機|頭殼|拍桌|上床|起床|臨床|病床|河床|溫床|船長|開刀|一刀|讀書|枕頭山|被告|被害|被迫|被動|入被|棉被套|紙條|報紙|筆記|筆試|主筆|親筆|大筆|手筆|伏筆|尺寸|英尺|公尺|順時針|逆時針|網路|上網|法網|情網|落網|漏網|魚網|網站|器官|機器人|器量|大器|成器|武器庫|兵器|容器|具體|工具人|道具|面具|家具店|輪流|輪胎皮|年輪|輪迴|輪到|一輪|台詞|台灣|上台|下台|舞台|講台|平台|後台|方針|連鎖|開紅盤|鐵飯碗|飛行傘)')),
]


def sense_heads(defi):
    """回傳 [(義項詞性, 詞頭說明)]，詞頭為該義項前兩句；略過反義詞包裝與附註"""
    out = []
    if not defi or defi.startswith('【'):
        return out
    for s in defi.split('；'):
        s = s.strip()
        if not s:
            continue
        m = re.match(r'^\(([^)]*)\)\s*', s)
        spos = m.group(1) if m else ''
        body = s[m.end():] if m else s
        if '之反義詞' in body:
            continue
        body = re.sub(r'（(同「[^」]*」|公視台語台新詞[^）]*|開源台語詞庫補充|臺灣植物名彙收錄[^）]*)）', '', body)
        sents = [x for x in re.split(r'[。]', body) if x.strip()]
        out.append((spos, '。'.join(sents[:2]) + '。'))
    return out


PTS_SPORT_TAGS = {
    '體育', '球類運動', '棒球', '野球', '亞運比賽項目', '健身', '武藝運動', '武術',
    '水上運動', '滑輪運動', '田徑', '體操', '籃球', '足球', '跤球', '游泳', '射箭',
    '馬術', '射擊', '自由車', '擊劍', '角力', '相偃', '空手道', '滑板', '有氧運動',
    '划船', '競技舞蹈', '跆拳道', '極限運動', '運動分類', '冬奧比賽項目',
    '2024巴黎奧運台灣隊參賽項目', '體育項目', '賽制', '投手', '守備', '野手',
    '進攻', '球種', '野球數據', '投手分工', '投手風格', '球員身份', '球團人員',
    '打擊數據', '教練', '裁判', '場務', '運動舞蹈', '電競',
    '運動器材', '體育器材'
}
PTS_DISH_TAGS = {'料理', '小吃', '甜品', '早餐店', '炸物', '糋路', '麵包', '麭', '速食'}
PTS_FOOD_TAGS = PTS_DISH_TAGS | {'飲食', '食食', '食物', '飲料', '咖啡', '調味料', '沾醬', '茶', '乳製品', '搵料', '黃豆製品', '零食', '肉', '水果', '馬鈴薯', '食品營養素', '料理方式'}
PTS_BODY_TAGS = {'健康', '傷病', '醫藥', '醫療', '顏面細節', '眼睛', '目睭', '鼻子', '筋肉', '肌肉', '新冠肺炎', '癌症', '醫美', '皺紋', '減肥', '毒品'}
PTS_APPAREL_TAGS = {'美妝保養', '化妝品', '護膚保養品', '穿著', '穿插', '妝法', '妝容', '美甲', '底妝', '定妝'}
PTS_TOOL_TAGS = {'科技產品', '硬體', '料理工具', '生活用品', '化妝用具', '化妝刷具', '化妝筅', '寵物用品', '動物伴用品', '運動器材', '體育器材'}
PTS_ART_TAGS = {'藝文', '音樂', '影視', '工藝', '字體排印', '書名', '冊名', '街舞', '智力運動'}
PTS_SOC_TAGS = {'政治', '經濟', '法律', '軍事', '商業', '民生', '媒體', '社群媒體', '社會新聞', '資訊戰', '治安', '警察', '消防', '弊案', '組織', '傳統產業', '農業', '畜牧', '科技', '軟體', '資訊', '網路', '電腦', '科學', '工程', '半導體', '化學', '物理', '交通', '物流', '印刷', '學生', '消費', '人名', '品牌名', '美國', '中國', '日本', '俄羅斯', '露西亞', '俄烏戰爭', '露烏戰爭', '兩岸', '印度', '越南', '西班牙', '泰國', '英國', '新竹', '氣候變遷'}


def classify_pts(hanji, raw_cat, defi):
    tags = [t.strip() for t in raw_cat[4:].split('/') if t.strip()]
    tag_set = set(tags)
    cats = set()
    txt = hanji + ' ' + defi

    if tag_set & PTS_SPORT_TAGS:
        if hanji not in ('奕手',):
            cats.add("體育")
        if '運動器材' in tag_set or '體育器材' in tag_set:
            cats.add("器物")
    if tag_set & PTS_TOOL_TAGS:
        cats.add("器物")
    if tag_set & PTS_APPAREL_TAGS:
        if re.search(r'(肌|眉|眼皮|眼袋|法令|下頦|淚溝|皺紋|黑眼圈|毛孔|臉型|面形|喙䫌)$', hanji) or re.search(r'(蘋果肌|烏目眉|喙䫌骨)', hanji):
            cats.add("身體")
        elif '顏面細節' not in tag_set and not (tag_set & {'化妝用具', '化妝刷具', '化妝筅'}):
            cats.add("服飾")
        elif tag_set & {'化妝品', '護膚保養品', '穿著', '穿插', '妝法', '妝容', '美甲', '底妝', '定妝'}:
            cats.add("服飾")
    if tag_set & PTS_BODY_TAGS:
        cats.add("身體")
        if '減肥' in tag_set:
            cats.add("動作")
    if tag_set & PTS_ART_TAGS:
        cats.add("文藝")
    if '天文' in tag_set:
        cats.add("天文")
    if '氣象' in tag_set:
        cats.add("天氣")
    if '地震' in tag_set or '地動' in tag_set or '地名' in tag_set:
        cats.add("地理")
    if '環境' in tag_set and not (tag_set & {'垃圾', '糞埽', '消防', '經濟'}):
        cats.add("地理")
    if tag_set & {'公共設施', '室內裝潢', '成格'} or (hanji.endswith(('店', '館', '場', '樓', '屋', '廠')) and '早餐店' not in tag_set and hanji not in ('頂半場', '下半場')):
        cats.add("建築")
    if hanji in ('頂半場', '下半場'):
        cats.discard("建築")
        cats.add("體育")
    if tag_set & {'宗教', '節慶'}:
        cats.add("民俗")
        if '節慶' in tag_set:
            cats.add("時空")
    if tag_set & {'身分', '人際關係', '育兒', '飼囝', '婚姻'}:
        if not (tag_set & (PTS_SPORT_TAGS | PTS_ART_TAGS | {'娛樂', '休閒活動', '公共設施', '政治', '經濟', '科技', '遊戲'})):
            cats.add("人生")
    if '時間' in tag_set:
        cats.add("時空")
    if tag_set & {'流行語', '成語'}:
        cats.add("言語")

    if tag_set & {'植物', '水果'} and not (tag_set & PTS_DISH_TAGS):
        cats.add("植物")
    if tag_set & {'動物', '寵物', '動物伴', '生物'} and not (tag_set & {'寵物用品', '動物伴用品'}):
        if '生物' in tag_set and re.search(r'(花|草|樹|木|竹|藤|瓜|果|蓮|梅|菜|菇|藻|蕨)', txt) and not (tag_set & {'動物', '寵物', '動物伴'}):
            cats.add("植物")
        elif re.search(r'(蟲|蟻|蜂|蝶|蛾|蚊|蠓|蠅|蟬|蝗|螂|蚤|蝨|蟀|蜘|蜈|蝸|金龜)', txt):
            cats.add("昆蟲")
        elif re.search(r'(魚|蝦|蟹|蟳|鰻|蚵|蛤|蜆|螺|鯊|鯨|豚|貝|水母|章魚|烏賊|魷|鮑|海參)', txt) and not re.search(r'(趖蟲|爬蟲|蜥|龜|鱷|蛙|蟾)', txt):
            cats.add("魚類")
        else:
            cats.add("動物")

    if tag_set & PTS_FOOD_TAGS and not (tag_set & {'料理工具'}):
        if not ((cats & {'動物', '魚類', '植物'}) and not (tag_set & PTS_DISH_TAGS)):
            cats.add("飲食")
        if tag_set & PTS_DISH_TAGS and not hanji.endswith('店') and not re.search(r'(醬|料)$', hanji):
            cats.add("菜餚")
            cats.add("飲食")

    if '娛樂' in tag_set or '休閒活動' in tag_set:
        if hanji in ('捘卵', 'thiàn-tòo') or '帳棚' in defi or '扭蛋' in defi:
            cats.add("器物")
        elif '壯遊' in hanji or '遊戲' in hanji:
            cats.add("動作")

    if tag_set & PTS_SOC_TAGS or '災害' in tag_set or '生活場域' in tag_set:
        if not (cats & {'體育', '文藝', '植物', '動物', '昆蟲', '魚類', '菜餚', '飲食', '服飾', '天文', '天氣', '地理', '建築'}):
            cats.add("社會")

    if not cats:
        cats.add("其他")
    return list(cats)


def classify_word(hanji, tailo, raw_cat, pos, defi, word_type=''):
    raw_cat = (raw_cat or '').strip()
    pos = pos or ''
    defi = defi or ''
    hanji = hanji or ''
    raw_list = [x.strip() for x in raw_cat.split(',') if x.strip()]
    cats = set()

    if hanji.endswith(('。', '？', '！')):
        return ["言語"]

    if raw_cat.startswith('PTS:'):
        return classify_pts(hanji, raw_cat, defi)

    # ---------- 0. 附錄 ----------
    if word_type == '附錄' or (raw_list and any('首字' in x or x == '全部' for x in raw_list)):
        if '百家姓' in defi:
            return ["其他"]
        if any('首字' in x for x in raw_list) or '全部' in raw_list or hanji.endswith('。'):
            return ["言語"]
        if '廟宇名' in defi or '廟宇' in raw_list:
            return ["民俗", "建築"]
        if '文教處所' in raw_list or '文教處所' in defi:
            res = ["建築"]
            txt = hanji + defi
            if re.search(r'(美術|藝術|偶戲|戲|音樂|文化|文學|故事|當代|電影|歌劇)', txt):
                res.append("文藝")
            if '天文' in hanji:
                res.append("天文")
            if '動物' in hanji:
                res.append("動物")
            if re.search(r'(植物|森林|林業)', hanji):
                res.append("植物")
            if '海洋' in hanji:
                res.append("魚類")
            return res
        if '節氣' in raw_list:
            return ["天氣", "時空"]
        if '站名' in defi or any(STATION_RAW_RE.search(x) for x in raw_list):
            if hanji.endswith(('車站', '車頭', '機場', '高鐵站', '捷運站')):
                return ["建築"]
            return ["其他"]
        if ('附錄－地名' in defi or '舊地名' in raw_list
                or any(ADMIN_PLACE_RAW_RE.search(x) for x in raw_list)):
            return ["地理"]
        # 外來詞等：落入一般流程

    heads = sense_heads(defi)
    noun_heads = [h for p, h in heads if (not p or '名詞' in p)]
    all_heads_txt = ' '.join(h for _, h in heads)
    first_head = heads[0][1] if heads else ''
    is_noun = ('名詞' in pos) or (not pos)
    only_verb_adj = pos and '名詞' not in pos

    # ---------- 1. 義項詞頭分類學標記（最可靠） ----------
    for h in noun_heads:
        if TAXO_BLOCK.search(h):
            continue
        if TAXO_INSECT.search(h) and hanji != "細菌" and '微生物' not in h and "魚蝦海獸" not in raw_list and not re.search(r'(甲殼|海中|蝦|蟹|水生)', h):
            cats.add("昆蟲")
        elif TAXO_FISH.search(h) and "昆蟲類" not in raw_list and not re.search(r'(蛞蝓|蝸牛|用肺呼吸|陸生)', h):
            cats.add("魚類")
        elif TAXO_PLANT.search(h):
            cats.add("植物")
        elif TAXO_ANIMAL.search(h) and "昆蟲類" not in raw_list and ("魚蝦海獸" not in raw_list or hanji == "龜") and "生理構造" not in raw_list:
            cats.add("動物")

    # ---------- 2. 原始分類（具體） ----------
    for rc in raw_list:
        t = STRONG_RAW.get(rc)
        if not t:
            continue
        # 實物類分類只給名詞
        if t in ("建築", "器物", "服飾", "植物", "動物", "魚類", "昆蟲", "地理") and only_verb_adj:
            continue
        if t == "建築" and cats & {"植物", "動物", "昆蟲", "魚類"}:
            continue
        if t == "建築" and re.search(r'^(枝骨|骨塊|口|局|台)$', hanji):
            continue
        if rc == "建築物、結構" and hanji == "塭":
            cats.update(["建築", "地理"])
            continue
        if rc == "生活用品" and "時間節令" in raw_list and hanji in ("農曆", "陰曆", "陽曆", "西曆", "國曆"):
            continue
        if rc == "珠寶飾品" and re.search(r'(價|礦|礦石|行情|市場|切割玻璃)', hanji + all_heads_txt):
            continue
        if rc == "衣帽鞋襪" and hanji in ("質地",):
            continue
        if rc == "婚喪喜慶" and hanji in ("人客", "來賓"):
            continue
        if rc == "宗族、家庭" and hanji in ("牛",):
            continue
        if rc == "宗族、家庭" and len(heads) >= 2 and any('姓氏' in h for _, h in heads) and not re.search(r'(父|母|兄|弟|姊|妹|子|孫|祖|夫|妻|親|家|族|宗|姓$)', hanji):
            continue
        if rc == "天文":
            if hanji in ("虹", "大氣", "山雺"):
                cats.add("天氣")
                continue
            if hanji == "夜景":
                cats.add("時空")
                continue
            if hanji in RAW_ASTRONOMY_EXCLUDE:
                continue
        if rc == "魚蝦海獸" and hanji in ("龜",):
            continue
        if rc == "昆蟲類" and hanji in RAW_INSECT_EXCLUDE:
            continue
        if rc == "體育、運動":
            if hanji in ("跳舞", "土風舞"):
                cats.add("文藝")
                continue
            if hanji in RAW_SPORT_EXCLUDE:
                continue
            if hanji == "扒龍船":
                cats.add("民俗")
            if hanji in RAW_SPORT_TOOL:
                cats.add("器物")
            cats.add("體育")
            continue
        if rc in ("醫療保健", "傷疾病痛") and (cats & {"植物", "動物", "魚類", "昆蟲"}):
            continue
        if rc in ("農林業", "漁牧業") and re.search(r'(農具|漁網|漁具|器具|工具)', all_heads_txt):
            cats.add("器物")
            continue
        if rc in ("戲劇、音樂", "文學、藝術") and hanji in RAW_ART_EXCLUDE:
            if hanji in RAW_ART_TOOL_MOVE:
                cats.add("器物")
                if hanji in ("木魚", "嘓魚"):
                    cats.add("民俗")
            continue
        # 單字多義詞嚴格檢查第一義項，避免第四、五引申義灌入具體主題
        if len(hanji) == 1 and len(heads) >= 2:
            if t == "人生" and (hanji in ("去", "底", "白", "發", "木", "艾", "李") or not re.search(r'(父|母|祖|兄|弟|姊|妹|子|女|夫|妻|親|婚|嫁|娶|生|死|喪|亡|老|幼|人|歲|齡|命|身世|姓|輩|嬰|孩)', first_head)):
                continue
            if t == "服飾" and (hanji in ("油", "鼻", "車", "金") or not re.search(r'(衣|衫|褲|裙|鞋|襪|帽|服|飾|戴|穿|縫|繡)', first_head)):
                continue
            if t == "身體" and (hanji in ("過", "推", "股", "火", "衣", "香") or not re.search(r'(身|體|頭|目|耳|鼻|喙|嘴|舌|齒|牙|面|臉|手|腳|跤|骨|血|皮|肌|肉|毛|髮|肝|肺|胃|腸|腎|心臟|病|痛|傷|瘡|體|器官)', first_head)):
                continue
            if t == "民俗" and (hanji in ("麻", "木", "春", "家", "主", "帖") or not re.search(r'(神|佛|鬼|仙|廟|祭|拜|禱|喪|殯|棺|節|俗|道教|佛教|巫)', first_head)):
                continue
        if rc == "廟宇":
            cats.add("建築")
        cats.add(t)

    # ---------- 2b. 細分原始分類：反應表情、個性氣質、縫紉理容、休閒娛樂、演藝職業 ----------
    if "反應、表情" in raw_list:
        if re.search(r'(屎|尿|屁|痰|瀾|涎|汗|血|目油|手液|吐|嘔|喘|嗽|噎|呃|咳|嚏|哈欠|反肚|反腹|肚脹|手銃|懍恂|掣|充血|吞|含|吸|吹|死人面|赤目|液體|鼻息聲|打呼|排泄|淚水|口水|噴嚏|打嗝)', hanji + ' ' + all_heads_txt) \
                and not re.search(r'(流目屎|目屎流|傷心|悲傷|委屈)', hanji + ' ' + all_heads_txt):
            if is_noun and not only_verb_adj:
                cats.add("身體")
            else:
                cats.add("動作")
        elif re.search(r'^(講|呾|喊|喝|叫|應|出喙|出聲|大舌|大聲|失聲|叫毋敢)$', hanji):
            cats.add("言語")
        elif re.search(r'(笑|哭|啼|怨|嘆|氣|怒|驚|喜|悲|愁|鬱|羞|歹勢|見笑|受氣|歡喜|傷心|心情|情緒|表情|臉色|面色|目箍紅|流目屎|叫苦|呻)', hanji + ' ' + all_heads_txt):
            cats.add("心情")

    if any(x in raw_list for x in ("個性風格", "氣質態度")):
        if hanji not in ("幼秀", "清秀"):
            if len(hanji) == 1:
                if hanji in ("愛", "恨", "驚", "氣", "鬱", "狂", "怨", "愁", "悲", "喜", "怒", "煩", "悶", "慼", "喠"):
                    cats.add("心情")
            else:
                cats.add("心情")

    if any(x in raw_list for x in ("縫紉洗熨", "理容、化妝")):
        if re.search(r'(店|間|院|館)$', hanji):
            cats.update(["建築", "社會"])
        elif re.search(r'(針|車|機|枋|斗|刀|梳|篦|鏡|盆|桶|箱|台|框|雪文|捋仔|攄仔|線|線頭|繩)$', hanji) and not (len(hanji) == 1 and hanji == "車"):
            cats.add("器物")
        elif hanji in ("毛尾仔", "髻", "髻仔鬃", "頭摠", "頭鬃尾", "烏鴉喙", "素面"):
            cats.add("身體")
        elif is_noun and not only_verb_adj and re.search(r'(布|綢|緞|紗|絲|絨|絹|紬|鈕|繐|穿插|耳鉤|耳環|袚鍊|鋏仔|箍仔|胭脂|芳水|芳粉|粉餅|粉條|膨粉|面油|針指|針黹|束腰)', hanji):
            cats.add("服飾")

    if hanji in ("歌手", "樂手", "鼓手", "琴手", "演員", "導演", "編劇", "畫家", "作家", "詩人", "丑", "小生", "小旦", "老生", "苦旦", "武生", "花旦") \
            or ("服務業及其他" in raw_list and re.search(r'(唱歌|演戲|戲劇|音樂|繪畫|寫作)', all_heads_txt)):
        cats.add("文藝")

    if "休閒、娛樂" in raw_list and hanji not in RAW_ENTERTAIN_EXCLUDE and not (cats & {"體育", "文藝", "植物", "動物", "昆蟲", "魚類", "天氣", "天文"}):
        if hanji == "園藝":
            cats.add("植物")
        elif hanji == "花燈":
            cats.update(["民俗", "器物"])
        elif hanji in RAW_ENTERTAIN_TOYS or hanji == "雞胿仔":
            cats.add("器物")
        elif re.search(r'(泅|泳|球|釣|登山|𬦰山|露營|健行|郊遊|野餐|韆鞦|走相掠|走相逐|流籠)', hanji) \
                or re.search(r'(游泳|戲水|球類|運動|競技|釣魚|鞦韆)', all_heads_txt):
            cats.add("體育")
            if hanji in RAW_SPORT_TOOL:
                cats.add("器物")
        elif re.search(r'(歌|曲|戲|劇|影|片|舞|藝|展|刊|冊|棋|謎猜|孽譎|點播|偶像|馬戲|音響|唱片|摺紙|閱讀|奕|迷宮|綜藝|武俠)', hanji) \
                or re.search(r'(電影|戲劇|音樂|歌曲|舞蹈|展覽|刊物|棋類|猜謎|馬戲)', all_heads_txt):
            cats.add("文藝")

    # 傳統節慶（時間節令 + 節慶/誕辰/祭祀釋義 → 民俗 + 時空）；節氣 → 天氣 + 時空
    if "時間節令" in raw_list and FESTIVAL_DEF_RE.search(all_heads_txt):
        cats.add("民俗")
        cats.add("時空")
    if hanji == "節氣" or "二十四節氣" in all_heads_txt:
        cats.update(["天氣", "時空"])
    if hanji in ("船", "帆"):
        cats.add("器物")

    # MOE 原先未對映之細類：動物形體、資源礦物、科技工業、旅運設施、旅行、災禍、廢棄物
    if "動物形體、行為" in raw_list and not (cats & {"植物", "飲食", "菜餚", "身體", "民俗"}):
        if is_noun and not only_verb_adj and not re.search(r'(肚|腸|腩|角|肉|血|耳|舌|皮|目|奶|頭)$', hanji):
            cats.add("動物")
    if "資源礦物" in raw_list and is_noun and not only_verb_adj and not (cats & {"植物", "飲食", "服飾", "民俗"}):
        if re.search(r'(土|地|石|砂|礦|水|泉|泥)$', hanji) and not re.search(r'(水泥|水道水|自來水|水銀|石灰|石膏|硼砂)', hanji):
            cats.add("地理")
        else:
            cats.add("器物")
    if "科技、工業" in raw_list and not (cats & {"天文", "飲食", "身體", "地理"}):
        if re.search(r'(工場|工廠|廠|窯|行|店)$', hanji):
            cats.add("建築")
        elif re.search(r'(工|匠|師)$', hanji) or re.search(r'^(工業|工程|化工|化驗)$', hanji):
            cats.add("社會")
        elif is_noun and not only_verb_adj:
            cats.add("器物")
    if "旅運設施" in raw_list:
        if re.search(r'(火車站|車站|車頭|機場|船廠|車廠|驛|燈塔|加油站)$', hanji):
            cats.add("建築")
        elif re.search(r'(渡口|渡頭|運河|港口|港|漁港|埠頭)$', hanji):
            cats.add("地理")
        elif re.search(r'(票|單|錢|護照)$', hanji):
            cats.add("社會")
        elif is_noun and not only_verb_adj and hanji not in ("站", "前驛", "後驛", "航線", "航空"):
            cats.add("器物")
    if "旅行" in raw_list:
        if re.search(r'(郊外|景點)$', hanji):
            cats.add("地理")
        elif re.search(r'(客棧|旅社|旅館|飯店)$', hanji):
            cats.add("建築")
        elif hanji in ("皮箱", "行李", "船"):
            cats.add("器物")
        elif hanji == "露營":
            cats.add("體育")
        elif re.search(r'(旅客|遊客|旅費|路費|觀光|旅遊|旅)$', hanji):
            cats.add("社會")
    if "災禍" in raw_list:
        if re.search(r'(水災|洘旱|風颱|火燒埔)', hanji):
            cats.add("天氣")
        elif re.search(r'(地動|地牛翻身|走山)', hanji):
            cats.add("地理")
        elif is_noun and not only_verb_adj:
            cats.add("社會")
    if "廢棄物" in raw_list:
        if re.search(r'(屎|尿|大便|痰)', hanji):
            cats.add("身體")
        elif hanji in ("甘蔗粕", "茶心粕"):
            cats.add("器物")

    # 其他動物：節肢/環節動物歸昆蟲
    if "其他動物" in raw_list and is_noun:
        if hanji == "細菌" or '微生物' in all_heads_txt:
            pass
        elif re.search(r'(節肢動物|環節動物|蜘蛛|蜈蚣|蚯蚓|蠍)', all_heads_txt):
            cats.add("昆蟲")
        elif not cats & {"昆蟲", "魚類"}:
            if re.search(r'(寄生|蟲)', all_heads_txt):
                cats.add("昆蟲")
            else:
                cats.add("動物")

    # 自然現象 → 天氣（需真正天氣字）
    if "自然現象" in raw_list and re.search(r'(風|雨|雷|電|雲|霜|雪|霧|露|雹|晴|陰|寒|熱|旱|颱|天|虹|霓)', hanji):
        if not re.search(r'(電燈|電話|電視|地震|電子|電源|電流|電壓|電器|電線|電池|電磁|電信|電腦|電機)', hanji):
            cats.add("天氣")

    # 飲食：食物/飲料（排除菸草、純場所、活體動物與非食物單字多義詞）
    food_raw = any(x in raw_list for x in ["食物、飲料、煙酒", "飲食行為"])
    tobacco = bool(TOBACCO.search(all_heads_txt)) or '薰' in hanji
    if food_raw:
        if tobacco:
            if is_noun:
                cats.add("器物")
        elif re.search(r'(店|廳|館|堂|廠|擔|莊|樓|倉|園|山|廍)$', hanji):
            pass
        elif (cats & {"動物", "魚類", "昆蟲"}) and not re.search(r'(肉|卵|蛋|乳|奶|脯|乾|鬆|酥|丸|翅|肚|腸|肝|膏|湯|羹|魚生|生魚)', hanji):
            pass
        elif hanji in ("破", "赤", "封", "素", "配", "過火"):
            pass
        else:
            cats.add("飲食")

    # ---------- 3. 菜餚 ----------
    if is_noun and not tobacco and not NOT_DISH.search(hanji) and not any(x in raw_list for x in ["生活用品", "生產工具", "飲食物具", "建築物、結構", "廢棄物"]):
        dish_head = any(DISH_HEAD.search(h) and not NOT_DISH_HEAD.search(h) for h in noun_heads)
        if (food_raw and (DISH_END.search(hanji) or dish_head)) or dish_head:
            if not cats & {"植物", "動物", "魚類", "昆蟲"} or dish_head:
                if not any(NOT_DISH_HEAD.search(h) for h in noun_heads) or dish_head:
                    cats.add("菜餚")
                    cats.add("飲食")

    # ---------- 4. 寬泛原始分類（僅在無其他具體主題時採用） ----------
    has_theme = bool(cats & THEMATIC)
    for rc in raw_list:
        if rc not in WEAK_RAW or rc in ("食物、飲料、煙酒", "飲食行為", "其他動物", "自然現象"):
            continue
        if has_theme:
            continue
        t = WEAK_RAW[rc]
        if rc == "地理":
            if is_noun and '方位詞' not in pos:
                cats.add("地理")
        elif rc == "居住環境":
            if is_noun and not only_verb_adj:
                if re.search(r'(庄|村|鄉|城|市|鎮|郊|田|園|埔|社區|都|區|地)$', hanji):
                    cats.add("地理")
                elif re.search(r'(厝|屋|房|樓|埕|院|宮|廳|亭|宅|舍|間)$', hanji):
                    cats.add("建築")
        elif rc == "房屋租賃、搬遷":
            if is_noun and not only_verb_adj:
                cats.add("社會")
        elif rc == "道路、橋梁":
            if is_noun and not only_verb_adj and re.search(r'(路|橋|街|巷|隧|空|溝|堤|圳|道|口|埕|墘|坪)$', hanji) \
                    and not re.search(r'(中途|半路|沿路|規路|中站|半中途|跤路|港路|山線|海線|門路|出路|後路)', hanji):
                cats.add("建築")
        elif rc == "交通、運輸":
            if hanji == "司機":
                cats.add("社會")
            elif hanji in ("半中站", "站"):
                cats.add("時空")
            elif is_noun and not only_verb_adj:
                cats.add("器物")
        elif rc == "相關器具、活動":
            if re.search(r'(民俗|祭典|廟會|習俗|祭拜|冬令進補|中元節)', all_heads_txt):
                cats.add("民俗")
            elif (is_noun and not only_verb_adj
                    and "時間節令" not in raw_list
                    and re.search(r'(器具|工具|用具|器皿|器材|樂器|家具|船隻|車輛|機器|刀|針|線|網|燈|傘)', all_heads_txt)
                    and not re.search(r'(卜卦|節日|日子|太陽|地理|風水|人名|牛郎|星座)', all_heads_txt)):
                cats.add("器物")
        elif rc == "教育、學術":
            if "生活用品" in raw_list or re.search(r'(用具|器具|工具|器材|文具|黑板|板擦|書架)', all_heads_txt):
                cats.add("器物")
            else:
                cats.add("社會")
        elif t:
            cats.add(t)

    # ---------- 5. 無可靠原始分類時：義項詞頭關鍵字 ----------
    if not (cats & THEMATIC) and heads:
        for cat, kw, block in HEAD_KW:
            if cat == "民俗" and "數詞、量詞" in raw_list and len(hanji) == 1:
                continue
            for p, h in heads:
                first = h
                if cat in ("建築", "地理", "服飾", "器物", "天文") and p and '名詞' not in p:
                    continue
                if kw.search(first) and not (block and block.search(first)):
                    cats.add(cat)
                    break

    # ---------- 6. 詞性 → 動作／狀態／言語／時空 ----------
    if any(x in raw_list for x in ["一般動詞-行為動詞", "一般動詞-活動動詞", "肢體動作", "感官動作", "生活勞動"]):
        cats.add("動作")
    elif '動詞' in pos and not ("一般動詞-靜態動詞" in raw_list and '名詞' not in pos):
        cats.add("動作")
    if any(x in raw_list for x in ["性質、程度", "形貌、體積", "體態樣貌", "顏色、氣味", "境況、狀態-擬人",
                                     "境況、狀態-擬物", "境況、狀態-擬事", "一般動詞-靜態動詞", "生活狀況",
                                     "才智能力", "道德評價"]) or '形容詞' in pos:
        cats.add("狀態")
    if '方位詞' in pos:
        cats.add("時空")
    if any(x in raw_list for x in ["助詞、嘆詞", "擬聲、擬態"]) or '嘆詞' in pos or '助詞' in pos or '熟語' in pos:
        cats.add("言語")

    # ---------- 7. 無釋義、無原始分類（及開源詞庫補充詞）：詞尾中心語素 ----------
    if not cats and len(hanji) >= 2 and is_noun and ((not defi) or word_type == '開源台語詞庫'):
        for cat, suf, block in SUFFIX_RULES:
            if suf.search(hanji) and not (block and block.search(hanji)):
                cats.add(cat)
                if cat == "菜餚":
                    cats.add("飲食")
                break

    if word_type == '開源台語詞庫' and not cats and len(hanji) >= 5 and re.search(r'(會贏|毋知|沉甕|慢啼|無牛|三尺|手骨|大爿|三碗|落眠|斗量|無肉|雷唚|過渡|飼金魚)', hanji):
        cats.add("言語")

    if not cats:
        cats.add("其他")
    return list(cats)


def main():
    db_path = "taigi_dict.db"
    print(f"Connecting to {db_path}...")
    conn = sqlite3.connect(db_path)
    c = conn.cursor()

    restore_and_enrich(conn)

    c.execute("PRAGMA table_info(words)")
    if "category_main" not in [col[1] for col in c.fetchall()]:
        c.execute("ALTER TABLE words ADD COLUMN category_main TEXT DEFAULT ''")

    c.execute("DROP TABLE IF EXISTS word_categories")
    c.execute("""
        CREATE TABLE word_categories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            word_id INTEGER NOT NULL,
            category_main TEXT NOT NULL,
            category_raw TEXT DEFAULT ''
        )
    """)

    c.execute("SELECT id, word_type, hanji, tailo, category, pos, definition FROM words")
    words = c.fetchall()
    print(f"Loaded {len(words)} words.")

    cat_inserts, word_updates, def_fallbacks = [], [], []
    cat_counts = defaultdict(int)
    for w_id, word_type, hanji, tailo, raw_cat, pos, defi in words:
        # 先前產生的「【臺華共同詞】X（領域：…）」不可再當釋義（會自我強化錯誤分類）
        clean_def = '' if (defi or '').startswith('【') else defi
        assigned = classify_word(hanji, tailo, raw_cat, pos, clean_def, word_type)
        primary = next((p for p in CATEGORY_PRIMARY_PRIORITY if p in assigned), "其他")
        word_updates.append((primary, w_id))
        if (not clean_def) and word_type in ("臺華共同詞", "近反義詞不單列詞目者", "開源台語詞庫"):
            label = "、".join(a for a in assigned if a != "其他") or primary
            def_fallbacks.append((f"【{word_type}】{hanji}（領域：{label}）", w_id))
        for cat in assigned:
            cat_counts[cat] += 1
            cat_inserts.append((w_id, cat, raw_cat or ''))

    c.executemany("INSERT INTO word_categories (word_id, category_main, category_raw) VALUES (?, ?, ?)", cat_inserts)
    c.executemany("UPDATE words SET category_main = ? WHERE id = ?", word_updates)
    c.executemany("UPDATE words SET definition = ? WHERE id = ?", def_fallbacks)
    c.execute("CREATE INDEX IF NOT EXISTS idx_wc_main ON word_categories(category_main)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_wc_word ON word_categories(word_id)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_words_cat_main ON words(category_main)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_words_last_rhyme ON words(last_rhyme)")
    conn.commit()
    conn.close()

    print("\n=== All Categories Rebuilt ===")
    for cat, cnt in sorted(cat_counts.items(), key=lambda x: -x[1]):
        print(f"  {cat}: {cnt}")


if __name__ == "__main__":
    main()
