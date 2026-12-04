"""
從 GitHub 開源台語辭庫與本地教典 ODS 補齊缺漏字詞與單字讀音（可重入執行）

整合來源：
1. 本地 ../台語/kautian.ods 原本因缺乏羅馬字而未入庫之「近反義詞不單列詞目者」（比對開源拼音補回讀音）
2. g0v/moedict-data-twblg（教育部臺灣台語常用詞辭典增補詞目與釋義）
3. ChhoeTaigi/KongsiTaigiTaiTaigiSinSuSukhooDataMirror（公視台語台台語新詞辭庫 2026-10 版，含 210 種標籤與 POJ）
4. ChhoeTaigi/ChhoeTaigiDatabase - TaioanSitbutMialui（臺灣植物名彙）
5. nrchan/TaigiWordlist（開源台語詞彙與學科術語、補缺單字讀音，並搭配 iTaigi 華語釋義）
6. kautian.ods 之 又唸作／合音唸作／俗唸作 單字讀音補全 char_readings
"""

import csv
import os
import re
import sys
import time
import zipfile
import urllib.request
import sqlite3
import xml.etree.ElementTree as ET
from pathlib import Path
from rhyme_helper import TaiwaneseRhymeMatcher

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')

ODS_PATH = "../台語/kautian.ods"
DB_PATH = "taigi_dict.db"

CACHE_CANDIDATES = [
    Path(r"C:\Users\user\.gemini\antigravity\brain\d88852cc-ec51-407a-bb0d-2433ed03790e\scratch\gh_taigi"),
    Path(__file__).parent / "scratch" / "gh_taigi",
]

GITHUB_URLS = {
    "kongsi_sinsu.csv": "https://raw.githubusercontent.com/ChhoeTaigi/KongsiTaigiTaiTaigiSinSuSukhooDataMirror/main/public/20261010-2358/bunji/KongsiTaigiTaiTaigiSinSuSukhooData.csv",
    "sitbut_plants.csv": "https://raw.githubusercontent.com/ChhoeTaigi/ChhoeTaigiDatabase/master/ChhoeTaigiDatabase/ChhoeTaigi_TaioanSitbutMialui.csv",
    "itaigi.csv": "https://raw.githubusercontent.com/ChhoeTaigi/ChhoeTaigiDatabase/master/ChhoeTaigiDatabase/ChhoeTaigi_iTaigiHoataiTuichiautian.csv",
    "g0v_words.csv": "https://raw.githubusercontent.com/g0v/moedict-data-twblg/master/uni/%E8%A9%9E%E7%9B%AE%E7%B8%BD%E6%AA%94.csv",
    "g0v_defs.csv": "https://raw.githubusercontent.com/g0v/moedict-data-twblg/master/uni/%E9%87%8B%E7%BE%A9.csv",
    "nrchan_db.csv": "https://raw.githubusercontent.com/nrchan/TaigiWordlist/master/TaigiDatabase.csv",
}

G0V_POS_MAP = {
    '1': '介詞', '2': '代詞', '3': '名詞', '4': '方位詞', '5': '助詞',
    '6': '形容詞', '7': '時間詞', '8': '副詞', '9': '動詞', '10': '連詞',
    '11': '量詞', '12': '嘆詞', '13': '狀態詞', '14': '疑問詞', '15': '數詞',
    '17': '熟語', '18': '擬聲詞'
}

EXTRA_RHYME_MAP = {
    'un': 'NASAL_EN',
    'ut': 'STOP_ET',
    'ng': 'NASAL_ON',
    'm': 'NASAL_ON',
}

PUA_RE = re.compile(r'[\ue000-\uf8ff\U000f0000-\U000fffff\U00100000-\U0010ffff]')
CJK_ONLY_RE = re.compile(r'^[\u4e00-\u9fff\u3400-\u4dbf\U00020000-\U0002ffff]+$')

matcher = TaiwaneseRhymeMatcher()


def get_cache_dir() -> Path:
    for p in CACHE_CANDIDATES:
        if p.exists() and any(p.glob("*.csv")):
            return p
    p = CACHE_CANDIDATES[-1]
    p.mkdir(parents=True, exist_ok=True)
    return p


def ensure_file(cache_dir: Path, filename: str) -> Path:
    p = cache_dir / filename
    if p.exists() and p.stat().st_size > 100:
        return p
    url = GITHUB_URLS[filename]
    print(f"Downloading {filename} from GitHub...")
    req = urllib.request.Request(url, headers={'User-Agent': 'Antigravity'})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = r.read()
    p.write_bytes(data)
    return p


def extract_rhyme_fields(tailo_str: str):
    if not tailo_str:
        return '', '', '', 0, 0
    main_pron = tailo_str.split('/')[0].strip()
    sylls = [s for s in re.split(r'[\s\-]+', main_pron) if s and s != '--']
    if not sylls:
        return '', '', '', 0, 0
    last_syll = sylls[-1]
    _, rhyme, tone = matcher.split_syllable(last_syll)
    res = matcher.get_rhyme_group(last_syll)
    grp = res['group_id'] if res else EXTRA_RHYME_MAP.get(rhyme, '')
    is_matched = 1 if grp else 0
    return last_syll, rhyme, grp, (tone if tone else 0), is_matched


def load_csv(path: Path):
    with open(path, 'r', encoding='utf-8-sig') as f:
        return list(csv.DictReader(f))


def read_ods_missing_and_variants(ods_path: str, existing_ids: set):
    if not os.path.exists(ods_path):
        return {}, []
    ns = {
        'table': 'urn:oasis:names:tc:opendocument:xmlns:table:1.0',
        'text': 'urn:oasis:names:tc:opendocument:xmlns:text:1.0',
        'office': 'urn:oasis:names:tc:opendocument:xmlns:office:1.0'
    }
    def cval(c):
        t = ''.join(p.text or '' for p in c.findall('.//text:p', ns)).strip()
        if not t:
            v = c.attrib.get('{urn:oasis:names:tc:opendocument:xmlns:office:1.0}value')
            if v is not None:
                return str(int(float(v))) if v.replace('.', '', 1).isdigit() else str(v)
        return t

    with zipfile.ZipFile(ods_path, 'r') as z:
        with z.open('content.xml') as f:
            root = ET.parse(f).getroot()
    t_map = {t.attrib.get('{urn:oasis:names:tc:opendocument:xmlns:table:1.0}name'): t
             for t in root.findall('.//table:table', ns)}

    missing_entries = {}
    wt = t_map.get('詞目')
    if wt is not None:
        for r in wt.findall('.//table:table-row', ns)[1:]:
            vals = [cval(x) for x in r.findall('.//table:table-cell', ns)]
            if vals and vals[0].isdigit():
                wid = int(vals[0])
                wtype = vals[1].strip() if len(vals) > 1 else ''
                hanji = re.sub(r'【.*?】', '', vals[2].strip() if len(vals) > 2 else '').strip()
                tailo = vals[3].strip() if len(vals) > 3 else ''
                cat = vals[4].strip() if len(vals) > 4 else ''
                if wid not in existing_ids and hanji and not tailo:
                    missing_entries[wid] = {'type': wtype, 'hanji': hanji, 'cat': cat}

    extra_chars = []
    for sname in ('又唸作', '俗唸作', '合音唸作'):
        st = t_map.get(sname)
        if st is None:
            continue
        for r in st.findall('.//table:table-row', ns)[1:]:
            vals = [cval(x) for x in r.findall('.//table:table-cell', ns)]
            if len(vals) >= 3 and vals[1].strip() and vals[2].strip():
                h = re.sub(r'【.*?】', '', vals[1].strip()).strip()
                t = vals[2].strip()
                if len(h) == 1 and not PUA_RE.search(h):
                    extra_chars.append((h, t))
    return missing_entries, extra_chars


def main():
    t0 = time.time()
    cache_dir = get_cache_dir()
    paths = {fn: ensure_file(cache_dir, fn) for fn in GITHUB_URLS}

    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()

    # 清除先前由本腳本寫入的增補資料，確保可重入且不重複
    c.execute("DELETE FROM words WHERE id >= 100000 OR word_type IN ('教育部增補詞', '公視台語台新詞', '臺灣植物名彙', '開源台語詞庫')")
    # 也清除先前回補的缺少原本羅馬字之近反義詞（將重新回補）
    conn.commit()

    # 讀出現有核心詞目（kautian.ods 原本入庫部分）
    existing_ids = set(r[0] for r in c.execute("SELECT id FROM words"))
    covered_norm = set()
    for (h,) in c.execute("SELECT hanji FROM words"):
        if h:
            covered_norm.add(h.replace('臺', '台'))

    # 載入外部資料集
    kongsi_rows = load_csv(paths['kongsi_sinsu.csv'])
    sitbut_rows = load_csv(paths['sitbut_plants.csv'])
    itaigi_rows = load_csv(paths['itaigi.csv'])
    g0v_word_rows = load_csv(paths['g0v_words.csv'])
    g0v_def_rows = load_csv(paths['g0v_defs.csv'])
    nrchan_rows = load_csv(paths['nrchan_db.csv'])

    # 索引查音與釋義表
    it_tl_by_h = {}
    it_gloss_by_h = {}
    for r in itaigi_rows:
        h = (r.get('HanLoTaibunKip') or '').strip()
        tl = (r.get('KipUnicode') or '').strip()
        hb = (r.get('HoaBun') or '').strip()
        if h and tl and not PUA_RE.search(h):
            it_tl_by_h.setdefault(h, tl)
        if h and hb and h not in it_gloss_by_h:
            it_gloss_by_h[h] = hb

    nr_tls_by_h = {}
    for r in nrchan_rows:
        h = (r.get('Hanji') or '').strip()
        tl = (r.get('TL') or '').strip()
        if h and tl and not PUA_RE.search(h):
            lst = nr_tls_by_h.setdefault(h, [])
            if tl not in lst:
                lst.append(tl)

    g0v_defs_by_id = {}
    for r in g0v_def_rows:
        mid = (r.get('主編碼') or '').strip()
        d = (r.get('釋義') or '').strip()
        p = G0V_POS_MAP.get((r.get('詞性代號') or '').strip(), '')
        if mid and d:
            g0v_defs_by_id.setdefault(mid, []).append((p, d))

    inserts = []

    def try_add_word(wid, wtype, hanji, tailo, raw_cat, pos, defi):
        hanji = (hanji or '').strip()
        tailo = (tailo or '').strip()
        if not hanji or not tailo or PUA_RE.search(hanji):
            return False
        norm = hanji.replace('臺', '台')
        if norm in covered_norm:
            return False
        last_s, rhyme, grp, tone, matched = extract_rhyme_fields(tailo)
        if not matched:
            return False
        covered_norm.add(norm)
        inserts.append((
            wid, wtype, hanji, tailo, raw_cat, pos, defi,
            len(hanji), hanji[-1], last_s, rhyme, grp, tone, matched, ''
        ))
        return True

    # 1. 回補本地 kautian.ods 原缺羅馬字的「近反義詞不單列詞目者」（如 飛機、塗蚓、皮戲、烏蝛仔、茶甌仔、樹欉）
    ods_missing, ods_extra_chars = read_ods_missing_and_variants(ODS_PATH, existing_ids)
    rec_cnt = 0
    for wid, info in ods_missing.items():
        if wid in existing_ids:
            continue
        h = info['hanji']
        tl = '/'.join(nr_tls_by_h.get(h, [])) or it_tl_by_h.get(h, '')
        if not tl:
            continue
        gloss = it_gloss_by_h.get(h, '')
        defi = f"同義或相關詞：{gloss}" if gloss else ''
        if try_add_word(wid, info['type'], h, tl, info['cat'], '', defi):
            rec_cnt += 1
    print(f"1. Recovered missing ODS 近反義詞 entries: {rec_cnt}")

    # 2. 補齊 g0v/moedict-data-twblg 官方教育部增補詞目
    g0v_cnt = 0
    for idx, r in enumerate(g0v_word_rows):
        h = re.sub(r'【.*?】', '', (r.get('詞目') or '')).strip()
        tl = (r.get('音讀') or '').strip()
        mid = (r.get('主編碼') or '').strip()
        if not h or not tl:
            continue
        d_items = g0v_defs_by_id.get(mid, [])
        pos_list = list(dict.fromkeys(p for p, _ in d_items if p))
        def_list = [f"({p}) {d}" if p else d for p, d in d_items]
        pos_str = '/'.join(pos_list)
        def_str = '；'.join(def_list)
        if try_add_word(100000 + idx, '教育部增補詞', h, tl, '', pos_str, def_str):
            g0v_cnt += 1
    print(f"2. Added g0v/MOE missing entries: {g0v_cnt}")

    # 3. 匯入公視台語台台語新詞辭庫 (2026-10 最新版)
    ks_cnt = 0
    for idx, r in enumerate(kongsi_rows):
        h = (r.get('漢字') or '').strip()
        tl = (r.get('KPL') or '').strip()
        poj = (r.get('POJ') or '').strip()
        hb = (r.get('對應華語') or '').strip()
        tags = (r.get('標籤') or '').strip()
        if not h or not tl or len(h) > 12:
            continue
        def_parts = []
        if hb:
            def_parts.append(f"(新詞) {hb}")
        note = []
        if tags:
            note.append(f"標籤：{tags}")
        if poj:
            note.append(f"POJ：{poj}")
        def_str = (def_parts[0] if def_parts else "(新詞)") + (f"（公視台語台新詞；{'；'.join(note)}）" if note else "（公視台語台新詞）")
        kid = int(r['id']) if (r.get('id') or '').isdigit() else idx
        wid = 200000 + kid
        raw_cat = f"PTS:{tags}" if tags else "PTS:"
        if try_add_word(wid, '公視台語台新詞', h, tl, raw_cat, '名詞' if not any(t in tags for t in ('流行語', '成語')) else '', def_str):
            ks_cnt += 1
    print(f"3. Added 公視台語台新詞 (KongsiTaigi): {ks_cnt}")

    # 4. 匯入臺灣植物名彙 (ChhoeTaigi_TaioanSitbutMialui)
    pl_cnt = 0
    for idx, r in enumerate(sitbut_rows):
        h = (r.get('HanLoTaibunPoj') or '').strip()
        tl = (r.get('KipUnicode') or '').strip()
        poj = (r.get('PojUnicode') or '').strip()
        if not h or not tl or not CJK_ONLY_RE.match(h):
            continue
        def_str = f"(名詞) 植物名。臺灣植物名彙收錄（POJ：{poj}）" if poj else "(名詞) 植物名。臺灣植物名彙收錄"
        pid = int(r['DictWordID']) if (r.get('DictWordID') or '').isdigit() else idx
        if try_add_word(300000 + pid, '臺灣植物名彙', h, tl, '花草樹木', '名詞', def_str):
            pl_cnt += 1
    print(f"4. Added 臺灣植物名彙 entries: {pl_cnt}")

    # 5. 匯入 nrchan/TaigiWordlist 補缺詞彙（純漢字 2-8 字，排除小政黨名與重複臺/台寫法）
    nr_cnt = 0
    seen_nr_norm = set()
    for idx, (h, tls) in enumerate(nr_tls_by_h.items()):
        if len(h) < 2 or len(h) > 8 or not CJK_ONLY_RE.match(h):
            continue
        if len(h) >= 3 and h.endswith('黨') and h not in ('中國國民黨', '民主進步黨', '民進黨', '台灣民眾黨', '時代力量'):
            continue
        norm = h.replace('臺', '台')
        if norm in seen_nr_norm:
            continue
        seen_nr_norm.add(norm)
        tl = '/'.join(tls[:3])
        gloss = it_gloss_by_h.get(h, '')
        def_str = f"{gloss}（開源台語詞庫補充）" if gloss else f"【開源台語詞庫】{h}"
        if try_add_word(400000 + idx, '開源台語詞庫', h, tl, '', '', def_str):
            nr_cnt += 1
    print(f"5. Added nrchan/TaigiWordlist curated missing words: {nr_cnt}")

    if inserts:
        c.executemany("""
            INSERT OR IGNORE INTO words (
                id, word_type, hanji, tailo, category, pos, definition,
                char_count, last_char, last_syllable, last_rhyme, rhyme_group,
                tone, is_rhyme_matched, category_main
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, inserts)

    # 6. 補全單字讀音 char_readings (ODS 又唸作/俗唸作/合音唸作 + nrchan 缺漏單字)
    seen_cr = set((r[0], r[1]) for r in c.execute("SELECT hanji, tailo FROM char_readings"))
    cr_inserts = []

    def try_add_char(ch, tl_str):
        if len(ch) != 1 or PUA_RE.search(ch):
            return
        for part in tl_str.split('/'):
            t = part.strip().lstrip('-')
            if not t or (ch, t) in seen_cr:
                continue
            last_s, rhyme, grp, tone, matched = extract_rhyme_fields(t)
            if not matched:
                continue
            seen_cr.add((ch, t))
            cr_inserts.append((ch, t, last_s, rhyme, grp, tone))

    for ch, tl in ods_extra_chars:
        try_add_char(ch, tl)
    for h, tls in nr_tls_by_h.items():
        if len(h) == 1 and CJK_ONLY_RE.match(h):
            for t in tls:
                try_add_char(h, t)

    if cr_inserts:
        c.executemany("INSERT INTO char_readings VALUES (?,?,?,?,?,?)", cr_inserts)
    print(f"6. Added {len(cr_inserts)} missing single-char readings to char_readings.")

    conn.commit()
    total_words = c.execute("SELECT COUNT(*) FROM words").fetchone()[0]
    total_cr = c.execute("SELECT COUNT(*) FROM char_readings").fetchone()[0]
    conn.close()
    print(f"\nDone in {time.time()-t0:.1f}s! DB now has {total_words} words, {total_cr} char_readings.")


if __name__ == "__main__":
    main()
