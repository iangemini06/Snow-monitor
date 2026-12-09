# Snow Monitor｜日本雪場雪況監測

公開版靜態網站，監測五個日本滑雪區域：Grandeco Snow Resort、NEKOMA Mountain 北區、赤倉溫泉、赤倉觀光 AKAKAN、岩原 Iwappara。

## 功能
- Open-Meteo 逐小時天氣及降雪預測
- 未來 24 小時預測降雪量
- 模式積雪深度、氣溫、風速及降水機率
- 每 3 小時 GitHub Actions 自動更新資料
- GitHub Pages 公開網站

## 部署
Workflow 位於 `.github/workflows/site.yml`。請在 GitHub Repository 的 Settings → Pages，將 Build and deployment 的 Source 設為 **GitHub Actions**。之後可在 Actions 頁面手動執行 `Snow Monitor refresh and deploy`，或等待排程執行。

## 資料限制
1. Open-Meteo 的 snowfall 與 snow_depth 是數值模式輸出，不是雪場實測。
2. JMA AMeDAS 積雪觀測尚未整合；需先核實各候選站的正式站號、積雪觀測項目及最新運作狀態。
3. 五個雪場的官方積雪數字尚未完成自動擷取與條款確認。
4. 雪場座標為區域預報代表點，不是雪場儀器位置。
5. 缺值不代表 0 cm；網站會保留來源與資料限制說明。

## 資料來源
- Open-Meteo Forecast API: https://open-meteo.com/en/docs
- Japan Meteorological Agency: https://www.jma.go.jp/

公開展示時請遵守各資料來源的授權及歸屬要求。


## JMA observed snowfall integration
The scheduled collector also reads the official JMA snowfall all-elements CSV (`sndall00_rct.csv`) for current 3-hour and 24-hour snowfall values where provided. Values retain JMA quality codes and timestamps.
