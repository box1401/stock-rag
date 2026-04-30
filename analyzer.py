import os
from google import genai

# --- 設定區塊 ---
API_KEY = "your_gemini_api_key_here"  # 從 https://aistudio.google.com/apikey 拿一組填進來
TARGET_COMPANY = "2330 台積電"
FILE_TO_ANALYZE = "2330_data.txt" 

def analyze_text(file_path, company_name):
    print(f"📄 正在讀取本地檔案 {file_path} ...")
    
    try:
        # 1. 直接在本地讀取文字檔，不透過雲端上傳！
        with open(file_path, "r", encoding="utf-8") as f:
            content_text = f.read()
            
        print("✅ 檔案讀取成功！")

        # 2. 使用新版套件初始化 Client
        client = genai.Client(api_key=API_KEY)

        # 3. 將文章內容直接塞進 Prompt 裡面
        prompt = f"""
        你現在是一個專業的台股研究員，請完全根據以下提供的資料內容，來分析 {company_name} 的基本面。
        如果資料中沒有提到的資訊，請回答「資料中未提及」，絕對不要自行編造。
        
        【以下是爬蟲抓取的最新資料】：
        {content_text}
        
        請幫我整理以下重點：
        1. 本期營收與利潤表現為何？
        2. 管理層對未來的展望或風險提示有哪些？
        3. 針對這家公司的基本面，列出 3 個最重要的亮點。
        """

        print("🧠 AI 正在閱讀並生成摘要報告...")
        
        # 4. 呼叫最穩定且免費額度最大的 2.5-flash 模型
        response = client.models.generate_content(
            model='gemini-2.5-flash',
            contents=prompt
        )
        
        return response.text

    except Exception as e:
        print(f"\n❌ 發生錯誤: {e}")
        return None

if __name__ == "__main__":
    if os.path.exists(FILE_TO_ANALYZE):
        report = analyze_text(FILE_TO_ANALYZE, TARGET_COMPANY)
        
        if report:
            print("\n" + "="*40 + " 分析報告 " + "="*40 + "\n")
            print(report)
            print("\n" + "="*90 + "\n")
    else:
        print(f"⚠️ 找不到檔案 {FILE_TO_ANALYZE}，請先確認是否已成功執行 crawler.py。")