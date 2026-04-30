import time
import requests
from ddgs import DDGS # 1. 換成最新的套件名稱

# --- 設定區塊 ---
TARGET_COMPANY = "2330 台積電"
SEARCH_QUERY = f"{TARGET_COMPANY} 營收 法說會"
OUTPUT_FILE = f"{TARGET_COMPANY.split()[0]}_data.txt"

def get_news_urls(query, max_results=5): # 多抓幾篇來增加成功率
    print(f"🔍 正在搜尋最新新聞: {query}")
    urls = []
    try:
        with DDGS() as ddgs:
            # 2. 改用 .news() 專門搜尋新聞分頁，避開 Yahoo 股市首頁
            results = list(ddgs.news(query, region='tw-tz', max_results=max_results))
            for res in results:
                # 新聞 API 回傳的網址欄位通常是 'url'
                url = res.get('url', res.get('href'))
                if url:
                    urls.append(url)
                    print(f"找到新聞: {res.get('title')}")
    except Exception as e:
        print(f"⚠️ 搜尋發生錯誤: {e}")
    return urls

def extract_article_text_with_jina(url):
    print(f"🕷️ 正在爬取內文: {url}")
    jina_url = f"https://r.jina.ai/{url}"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
    }
    try:
        response = requests.get(jina_url, headers=headers, timeout=20)
        
        if response.status_code == 200:
            return response.text
        else:
            print(f"⚠️ 抓取失敗，狀態碼: {response.status_code}")
            return ""
    except Exception as e:
        print(f"⚠️ 爬取失敗: {e}")
        return ""

if __name__ == "__main__":
    news_urls = get_news_urls(SEARCH_QUERY)
    all_content = f"以下是關於 {TARGET_COMPANY} 的最新搜尋彙整資料：\n\n"
    
    if not news_urls:
        print("⚠️ 找不到任何網址。")
    else:
        success_count = 0
        for url in news_urls:
            text = extract_article_text_with_jina(url)
            # 確保抓下來的內容夠長，不是短短的錯誤代碼
            if text and len(text) > 150: 
                all_content += f"【來源網址】: {url}\n"
                all_content += f"【內文】:\n{text}\n"
                all_content += "-" * 50 + "\n\n"
                success_count += 1
            time.sleep(3) 
            
        with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
            f.write(all_content)
            
        print(f"✅ 爬蟲任務完成！成功抓取了 {success_count} 篇文章，請打開 {OUTPUT_FILE} 檢查。")