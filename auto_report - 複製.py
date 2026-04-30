import os
import time
import requests
from ddgs import DDGS
from google import genai
from datetime import datetime

# ================= 設定區塊 =================
API_KEY = " "  # ⚠️ 建議使用新申請的金鑰
STOCK_LIST = ["2330 台積電", "2454 聯發科", "2317 鴻海", "0050 元大台灣50", "3711 日月光投控", "2345 智邦", "2357 華碩", "3231 緯創", "6770 力積電", "2408 南亞科", "2303 聯電", "3483 辛耘", "2308 台達電", "3416 融程電", "2356 英業達", "1802 台玻", "2485 兆赫", "2367 耀華", "6285 啟碁", "3491 昇達科", "2313 華通"] 
# ============================================

client = genai.Client(api_key=API_KEY)

def get_news_content(company, mode):
    """
    mode 'daily': 抓取 24 小時內動態
    mode 'weekly': 抓取基本面核心消息
    """
    if mode == 'daily':
        query = f"{company} 最新消息 OR 供應鏈 OR 外資評等"
        time_limit = 'd' # 限制在 1 天內
        print(f"📡 [1/3] 正在雷達掃描 {company} 的 24H 動態...")
    else:
        query = f"{company} 營收 法說會 財報"
        time_limit = 'w' # 基本面抓取 1 週內的資料較完整
        print(f"📊 [1/3] 正在生成 {company} 的深度基本面報告...")

    urls = []
    try:
        with DDGS() as ddgs:
            # 使用 timelimit 參數確保資訊新鮮度
            results = list(ddgs.news(query, region='tw-tz', max_results=5, timelimit=time_limit))
            for res in results:
                url = res.get('url', res.get('href'))
                if url: urls.append(url)
    except Exception as e:
        print(f"⚠️ 搜尋發生錯誤: {e}")

    all_content = f"【搜尋模式：{mode}】\n"
    headers = {"User-Agent": "Mozilla/5.0"}
    for url in urls:
        jina_url = f"https://r.jina.ai/{url}"
        try:
            response = requests.get(jina_url, headers=headers, timeout=20)
            if response.status_code == 200:
                all_content += f"【來源】: {url}\n【內文】:\n{response.text}\n{'-'*30}\n"
        except: pass
        time.sleep(2)
    return all_content

def generate_report(company, content_text, mode):
    """根據模式切換 AI 的分析邏輯"""
    if mode == 'daily':
        prompt_logic = f"""
        你現在是「產業動態雷達」分析師。請從以下 24 小時內的新聞中，為 {company} 提取：
        1. 【今日核心動態】：發生了什麼足以影響股價或營運的新事件？
        2. 【法人觀點】：外資評等、目標價變動或法人最新看法。
        3. 【風險/機會預警】：是否有提到競爭對手動作、供應鏈調整或宏觀風險？
        (若內容皆為舊聞，請直接註明「今日無重大新動態」)
        """
    else:
        prompt_logic = f"""
        你現在是資深基本面研究員。請針對 {company} 進行本週深度回顧：
        1. 【財務體質】：最新公佈的營收數字與年增/月增率分析。
        2. 【長期展望】：管理層對未來一季或一年的營運導引(Guidance)。
        3. 【投資亮點】：列出 3 個支撐基本面的核心競爭力。
        """

    full_prompt = f"{prompt_logic}\n\n資料內容：\n{content_text}"
    
    try:
        
        response = client.models.generate_content(model='gemini-2.5-flash', contents=full_prompt)
        return response.text
    except: return None

if __name__ == "__main__":
    now = datetime.now()
    today_str = now.strftime("%Y-%m-%d")
    weekday = now.weekday() # 0 是週一, 1 是週二... 6 是週日

    # 🛠️ 核心邏輯修改：週一(0) 執行週報，週二(1)至週五(4) 執行雷達，其餘休息
    if weekday == 0:
        mode = 'weekly'
    elif 1 <= weekday <= 4:
        mode = 'daily'
    else:
        print(f"😴 今日為週末，自動化排程暫停執行。")
        exit()

    report_type_name = "深度基本面週報" if mode == 'weekly' else "每日動態雷達"
    report_dir = "Daily_Reports"
    if not os.path.exists(report_dir): os.makedirs(report_dir)

    print(f"🚀 啟動 {today_str} ({report_type_name}) 任務...")

    for stock in STOCK_LIST:
        print(f"--- 處理中: {stock} ---")
        content = get_news_content(stock, mode)
        
        if len(content) > 200:
            report = generate_report(stock, content, mode)
            if report:
                stock_parts = stock.split()
                stock_code = stock_parts[0]
                stock_name = stock_parts[1] if len(stock_parts) > 1 else ""
                
                filename = f"{report_dir}/{today_str}_{stock_code}_{mode}.md"
                with open(filename, "w", encoding="utf-8") as f:
                    f.write(f"# {stock} {report_type_name} ({today_str})\n\n")
                    # 修正標籤：代號加 s 確保 Obsidian 識別，並加上模式標籤
                    f.write(f"**標籤**： #s{stock_code} #{stock_name} #{mode} \n\n")
                    f.write("---\n\n")
                    f.write(report)
                print(f"💾 報告儲存成功: {filename}\n")
        else:
            print(f"⚠️ {stock} 無法抓取到足夠的新資訊，跳過本次分析。\n")
        time.sleep(5)