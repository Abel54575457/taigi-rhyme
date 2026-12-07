"""
台語押韻比對與台羅(Tâi-lô) ⇄ 白話字(POJ) 雙向轉換核心工具 (Taiwanese Rhyme Helper)
支援教育部臺灣閩南語羅馬字拼音方案 (Tâi-lô) 與傳統白話字 (Pe̍h-ōe-jī / POJ) 音節解析、
五大拼寫差異與調號位置精準轉換、以及十三部押韻歸類
"""

import json
import re
import sys
import unicodedata
from pathlib import Path
from typing import Optional, Dict, Any, List, Tuple

# 避免 Windows cp950 終端機編碼錯誤
if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')


# 聲調符號對照表 (Unicode 組合或預組字符轉換成無調符號)
TONE_DIACRITICS_MAP = {
    'á': 'a', 'à': 'a', 'â': 'a', 'ā': 'a', 'a̍': 'a', 'a̋': 'a', 'ă': 'a',
    'é': 'e', 'è': 'e', 'ê': 'e', 'ē': 'e', 'e̍': 'e', 'e̋': 'e', 'ĕ': 'e',
    'í': 'i', 'ì': 'i', 'î': 'i', 'ī': 'i', 'i̍': 'i', 'i̋': 'i', 'ĭ': 'i',
    'ó': 'o', 'ò': 'o', 'ô': 'o', 'ō': 'o', 'o̍': 'o', 'ő': 'o', 'ŏ': 'o',
    'ú': 'u', 'ù': 'u', 'û': 'u', 'ū': 'u', 'u̍': 'u', 'ű': 'u', 'ŭ': 'u',
    'ḿ': 'm', 'm̀': 'm', 'm̂': 'm', 'm̄': 'm', 'm̍': 'm',
    'ń': 'n', 'ǹ': 'n', 'n̂': 'n', 'n̄': 'n', 'n̍': 'n',
}

# Unicode Combining Diacritics 聲調對應 (台羅/白話字)
DIACRITIC_TO_TONE = {
    '\u0301': 2,  # acute (2聲 陰上)
    '\u0300': 3,  # grave (3聲 陰去)
    '\u0302': 5,  # circumflex (5聲 陽平)
    '\u030c': 6,  # caron (6聲 陽上)
    '\u0306': 6,  # breve
    '\u0304': 7,  # macron (7聲 陽去)
    '\u030d': 8,  # vertical line above (8聲 陽入)
    '\u030b': 9,  # double acute (9聲)
}

TONE_TO_COMB = {
    2: '\u0301',  # acute
    3: '\u0300',  # grave
    5: '\u0302',  # circumflex
    6: '\u030c',  # caron
    7: '\u0304',  # macron
    8: '\u030d',  # vertical line above
    9: '\u030b',  # double acute
}

# 台語聲母列表 (由長到短排序以優先匹配複合聲母)
INITIALS = [
    'tsh', 'chh',  # ㄘ (台羅 tsh / 白話字 chh)
    'ts', 'ch',    # ㄗ (台羅 ts / 白話字 ch)
    'ph',          # ㄆ
    'th',          # ㄊ
    'kh',          # ㄎ
    'ng',          # ㄫ
    'p', 'b', 'm',
    't', 'd', 'n', 'l',
    'k', 'g', 'h',
    's', 'j'
]

# 識別羅馬字音節的正則（涵蓋台羅與白話字所有預組字母、組合調號、鼻化上標 ⁿ、o͘ 右上點）
ROMAN_SYLLABLE_RE = re.compile(r'[a-zA-Z\u00c0-\u024f\u1e00-\u1eff\u0300-\u036f\u207f·•]+[0-9]?')


class TaiwaneseRhymeMatcher:
    def __init__(self, json_path: Optional[str] = None):
        if json_path is None:
            json_path = Path(__file__).parent / "rhyme_groups.json"
        
        with open(json_path, "r", encoding="utf-8") as f:
            self.rhyme_groups: Dict[str, Dict[str, Any]] = json.load(f)
        
        # 建立 韻母 variant -> group_id 的快速反查索引 (同時收錄台羅與白話字韻母)
        self.variant_to_group: Dict[str, str] = {}
        for group_id, info in self.rhyme_groups.items():
            for v in info.get("variants", []):
                v_low = v.lower()
                self.variant_to_group[v_low] = group_id
                poj_v = self.tl_rhyme_to_poj(v_low)
                self.variant_to_group[poj_v] = group_id

    @staticmethod
    def normalize_rhyme_to_tl(rhyme: str) -> str:
        """
        將白話字(POJ)或台羅韻母統一正規化為教育部台羅(Tâi-lô)標準韻母
        例如: 'oaⁿ' -> 'uann', 'aⁿ' -> 'ann', 'o͘' -> 'oo', 'oe' -> 'ue', 'eng' -> 'ing', 'ek' -> 'ik'
        """
        if not rhyme:
            return ""
        r = rhyme.strip().lower()
        r = r.replace('hⁿ', 'nnh').replace('h\u207f', 'nnh')
        r = r.replace('ⁿ', 'nn').replace('\u207f', 'nn')
        decomp = unicodedata.normalize('NFD', r)
        decomp = re.sub(r'o([\u0300-\u036f]*)[\u0358·•]', r'oo\1', decomp)
        r = "".join(ch for ch in decomp if unicodedata.category(ch) != 'Mn')
        for k, v in TONE_DIACRITICS_MAP.items():
            r = r.replace(k, v)
        if r.endswith('hnn'):
            r = r[:-3] + 'nnh'
        if r == 'ien':
            r = 'ian'
        elif r == 'iet':
            r = 'iat'
        if r.startswith('oa'):
            r = 'ua' + r[2:]
        elif r.startswith('oe'):
            r = 'ue' + r[2:]
        if r == 'eng':
            r = 'ing'
        elif r == 'ek':
            r = 'ik'
        elif r == 'ou':
            r = 'oo'
        return r

    @staticmethod
    def tl_rhyme_to_poj(rhyme: str) -> str:
        """
        將教育部台羅(Tâi-lô)韻母轉換為傳統白話字(POJ)韻母
        例如: 'uann' -> 'oaⁿ', 'ann' -> 'aⁿ', 'oo' -> 'o͘', 'ue' -> 'oe', 'ing' -> 'eng', 'ik' -> 'ek'
        """
        if not rhyme:
            return ""
        r = TaiwaneseRhymeMatcher.normalize_rhyme_to_tl(rhyme)
        if r == 'ing':
            return 'eng'
        if r == 'ik':
            return 'ek'
        if r == 'oo':
            return 'o\u0358'
        if r == 'ooh':
            return 'o\u0358h'
        if r == 'ioo':
            return 'io\u0358'
        if r == 'iooh':
            return 'io\u0358h'
        if r.startswith('ua'):
            r = 'oa' + r[2:]
        elif r.startswith('ue'):
            r = 'oe' + r[2:]
        if r.endswith('nnh'):
            r = r[:-3] + 'h\u207f'
        elif r.endswith('nn'):
            r = r[:-2] + '\u207f'
        return r

    @staticmethod
    def strip_tone(syllable: str) -> Tuple[str, Optional[int]]:
        """
        移除音節中的聲調符號或數字聲調（完整支援台羅與白話字 POJ），
        回傳 (正規化台羅無調音節, 聲調數字 1~8)
        例如: 'tshiâng' -> ('tshiang', 5), 'chhiûⁿ' -> ('tshiunn', 5), 'hóe' -> ('hue', 2), 'kó͘' -> ('koo', 2)
        """
        s = syllable.strip().lower()
        if not s:
            return "", None
            
        is_neutral = False
        if s.startswith('--'):
            is_neutral = True
            s = s[2:]
        
        # 檢查結尾數字調號
        tone_num = None
        if s and s[-1].isdigit():
            tone_num = int(s[-1])
            s = s[:-1]
        
        # 處理 POJ 鼻化符號 -hⁿ -> -nnh, -ⁿ -> -nn
        s = s.replace('hⁿ', 'nnh').replace('h\u207f', 'nnh')
        s = s.replace('ⁿ', 'nn').replace('\u207f', 'nn')
        
        # 先進行 NFD 分解，確保帶調號的 ó͘ / ō͘ 能正確識別出 \u0358 (o͘ 右上點) 與調號
        decomposed = unicodedata.normalize('NFD', s)
        decomposed = re.sub(r'o([\u0300-\u036f]*)[\u0358·•]', r'oo\1', decomposed)
        
        filtered = []
        for ch in decomposed:
            if ch in DIACRITIC_TO_TONE and tone_num is None:
                tone_num = DIACRITIC_TO_TONE[ch]
            if unicodedata.category(ch) != 'Mn':
                filtered.append(ch)
        s = "".join(filtered)
        
        # 替換殘留的特殊預組字母
        for k, v in TONE_DIACRITICS_MAP.items():
            s = s.replace(k, v)
            
        clean_s = re.sub(r'[^a-z]', '', s)
        
        # 若仍無聲調，依舒聲/入聲規則判定本調
        if tone_num is None and is_neutral:
            tone_num = 0
        elif tone_num is None and clean_s:
            if clean_s[-1] in ('p', 't', 'k', 'h'):
                tone_num = 4  # 陰入聲 (無調符塞音/喉塞音尾)
            else:
                tone_num = 1  # 陰平聲 (舒聲預設為1聲)
                
        return clean_s, tone_num

    def split_syllable(self, syllable: str) -> Tuple[str, str, Optional[int]]:
        """
        將音節（台羅或白話字）拆分為標準台羅 (聲母, 韻母, 聲調)
        例如: 'tshiâng' -> ('tsh', 'iang', 5)
              'chhiûⁿ'  -> ('tsh', 'iunn', 5)
              'kóaⁿ'    -> ('k', 'uann', 2)
              'chúi'    -> ('ts', 'ui', 2)
              'hóe'     -> ('h', 'ue', 2)
              'ko͘'      -> ('k', 'oo', 1)
        """
        clean_s, tone = self.strip_tone(syllable)
        clean_s = re.sub(r'[^a-z]', '', clean_s)
        if not clean_s:
            return "", "", tone
        
        # 匹配聲母
        matched_initial = ""
        remainder = clean_s
        for init in INITIALS:
            if clean_s.startswith(init):
                # 排除單獨的 m/ng 韻化音節 (例如 ng5 黃、m7 毋，此時 ng/m 是韻母不是聲母)
                if clean_s == init and init in ('m', 'ng'):
                    break
                # 排除 ngh / mh 喉塞音韻化音節
                if clean_s in ('ngh', 'mh'):
                    break
                matched_initial = init
                remainder = clean_s[len(init):]
                break

        # 正規化白話字聲母 chh/ch 為台羅 tsh/ts
        if matched_initial == 'chh':
            matched_initial = 'tsh'
        elif matched_initial == 'ch':
            matched_initial = 'ts'

        # 正規化白話字韻母 oa/oe/eng/ek 為台羅 ua/ue/ing/ik
        remainder = self.normalize_rhyme_to_tl(remainder)
                
        return matched_initial, remainder, tone

    @classmethod
    def apply_tone_to_poj_rhyme(cls, poj_rhyme: str, tone: Optional[int]) -> str:
        """
        依傳統白話字 (POJ) 調號規則將聲調標記於 POJ 韻母上：
        - o͘ 標於 o 上（ó͘, ò͘, ô͘, ō͘, o̍͘h）
        - oa, oaⁿ（無塞音/鼻音韻尾）標於 o 上（óa, òa, ôa, ōa, óaⁿ, òaⁿ）；若有韻尾 oan, oat, oah, oai 則標於 a 上
        - oe, oeⁿ 標於 o 上（óe, òe, ôe, ōe）；oeh 標於 e 上（goe̍h, koe̍h, poe̍h）
        - ui, uih, uiⁿ 標於 u 上（úi, ùi, ûi, ūi）
        - iu 標於 u 上（iú, iù, iû, iū）
        - 其餘依 a > e > o > u > i > ng > m 順序標記
        """
        if not poj_rhyme or tone not in TONE_TO_COMB:
            return poj_rhyme
        comb = TONE_TO_COMB[tone]

        if 'o\u0358' in poj_rhyme:
            idx = poj_rhyme.index('o\u0358')
            marked_o = unicodedata.normalize('NFC', 'o' + comb) + '\u0358'
            return poj_rhyme[:idx] + marked_o + poj_rhyme[idx+2:]

        core = poj_rhyme.replace('\u207f', '')
        target_idx = -1
        if core in ('oa', 'oe'):
            target_idx = poj_rhyme.find('o')
        elif core in ('ui', 'uih'):
            target_idx = poj_rhyme.find('u')
        elif 'a' in poj_rhyme:
            target_idx = poj_rhyme.find('a')
        elif 'e' in poj_rhyme:
            target_idx = poj_rhyme.find('e')
        elif 'o' in poj_rhyme:
            target_idx = poj_rhyme.find('o')
        elif 'iu' in poj_rhyme:
            target_idx = poj_rhyme.find('u')
        elif 'u' in poj_rhyme:
            target_idx = poj_rhyme.find('u')
        elif 'i' in poj_rhyme:
            target_idx = poj_rhyme.find('i')
        elif 'ng' in poj_rhyme:
            target_idx = poj_rhyme.find('n')
        elif 'm' in poj_rhyme:
            target_idx = poj_rhyme.find('m')

        if target_idx == -1:
            return poj_rhyme
        ch = poj_rhyme[target_idx]
        marked = unicodedata.normalize('NFC', ch + comb)
        return poj_rhyme[:target_idx] + marked + poj_rhyme[target_idx+1:]

    @classmethod
    def apply_tone_to_tl_rhyme(cls, tl_rhyme: str, tone: Optional[int]) -> str:
        """
        依教育部台羅 (Tâi-lô) 調號規則將聲調標記於台羅韻母上：
        - 順序：a > oo (第一個 o) > e > o > iu (標於 u) / ui (標於 i) > u > i > ng (標於 n) > m
        """
        if not tl_rhyme or tone not in TONE_TO_COMB:
            return tl_rhyme
        comb = TONE_TO_COMB[tone]

        target_idx = -1
        if 'a' in tl_rhyme:
            target_idx = tl_rhyme.find('a')
        elif 'oo' in tl_rhyme:
            target_idx = tl_rhyme.find('oo')
        elif 'e' in tl_rhyme:
            target_idx = tl_rhyme.find('e')
        elif 'o' in tl_rhyme:
            target_idx = tl_rhyme.find('o')
        elif 'iu' in tl_rhyme:
            target_idx = tl_rhyme.find('u')
        elif 'ui' in tl_rhyme:
            target_idx = tl_rhyme.find('i')
        elif 'u' in tl_rhyme:
            target_idx = tl_rhyme.find('u')
        elif 'i' in tl_rhyme:
            target_idx = tl_rhyme.find('i')
        elif 'ng' in tl_rhyme:
            target_idx = tl_rhyme.find('n')
        elif 'm' in tl_rhyme:
            target_idx = tl_rhyme.find('m')

        if target_idx == -1:
            return tl_rhyme
        ch = tl_rhyme[target_idx]
        marked = unicodedata.normalize('NFC', ch + comb)
        return tl_rhyme[:target_idx] + marked + tl_rhyme[target_idx+1:]

    def convert_syllable_to_poj(self, syllable: str) -> str:
        raw = syllable.strip()
        if not raw:
            return syllable
        if len(raw) >= 2 and raw.isupper() and any(ch.isalpha() for ch in raw):
            return syllable
        is_title = raw[0].isupper()
        init, tl_rhyme, tone = self.split_syllable(raw)
        if not init and not tl_rhyme:
            return syllable
        # 若無匹配到有效韻母（如英文單字），維持原樣
        if tl_rhyme and tl_rhyme not in self.variant_to_group:
            return syllable
        poj_init = 'chh' if init == 'tsh' else ('ch' if init == 'ts' else init)
        poj_rhyme = self.apply_tone_to_poj_rhyme(self.tl_rhyme_to_poj(tl_rhyme), tone)
        res = poj_init + poj_rhyme
        if is_title and res:
            res = res[0].upper() + res[1:]
        return res

    def convert_syllable_to_tl(self, syllable: str) -> str:
        raw = syllable.strip()
        if not raw:
            return syllable
        if len(raw) >= 2 and raw.isupper() and any(ch.isalpha() for ch in raw):
            return syllable
        is_title = raw[0].isupper()
        init, tl_rhyme, tone = self.split_syllable(raw)
        if not init and not tl_rhyme:
            return syllable
        if tl_rhyme and tl_rhyme not in self.variant_to_group:
            return syllable
        tl_marked = self.apply_tone_to_tl_rhyme(tl_rhyme, tone)
        res = init + tl_marked
        if is_title and res:
            res = res[0].upper() + res[1:]
        return res

    def tailo_to_poj(self, text: str) -> str:
        """
        將台羅拼音字串（含連字號、斜線、多音節句子）精準轉換為白話字 (POJ)
        """
        if not text:
            return ""
        return ROMAN_SYLLABLE_RE.sub(lambda m: self.convert_syllable_to_poj(m.group(0)), text)

    def poj_to_tailo(self, text: str) -> str:
        """
        將白話字 (POJ) 字串精準轉換為教育部台羅拼音 (Tâi-lô)
        """
        if not text:
            return ""
        return ROMAN_SYLLABLE_RE.sub(lambda m: self.convert_syllable_to_tl(m.group(0)), text)

    def get_rhyme_group(self, syllable: str) -> Optional[Dict[str, Any]]:
        """
        查詢特定音節（支援台羅與白話字）屬於哪一個韻部
        """
        _, rhyme, _ = self.split_syllable(syllable)
        
        group_id = self.variant_to_group.get(rhyme)
        if group_id:
            group_info = self.rhyme_groups[group_id]
            return {
                "input": syllable,
                "rhyme": rhyme,
                "rhyme_poj": self.tl_rhyme_to_poj(rhyme),
                "group_id": group_id,
                "description": group_info["description"],
                "type": group_info["type"],
                "all_variants": group_info["variants"]
            }
        return None

    def can_rhyme(self, syllable1: str, syllable2: str) -> Tuple[bool, Optional[str]]:
        """
        判斷兩個音節是否押韻 (屬於同一韻部)
        """
        info1 = self.get_rhyme_group(syllable1)
        info2 = self.get_rhyme_group(syllable2)
        
        if not info1 or not info2:
            return False, None
            
        if info1["group_id"] == info2["group_id"]:
            return True, info1["group_id"]
        return False, None


if __name__ == "__main__":
    matcher = TaiwaneseRhymeMatcher()
    
    test_cases = [
        "kha", "hoa", "hoaⁿ", "chhiâng", "bāng", "soaⁿ", "koan", 
        "oe", "teh", "chhiat", "kok", "hó͘", "chhùi", "seng", "tek"
    ]
    
    print("=== 白話字 (POJ) 與台羅音節歸納測試 ===")
    for word in test_cases:
        res = matcher.get_rhyme_group(word)
        if res:
            print(f"[{word:8s}] -> 台羅韻母: {res['rhyme']:6s} (POJ: {res['rhyme_poj']:6s}) | 韻部: {res['group_id']:12s}")
        else:
            print(f"[{word:8s}] -> 未能匹配韻部")
