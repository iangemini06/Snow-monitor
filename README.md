# Snow Monitor｜日本雪場雪況監測

公開版靜態網站，監測 10 個日本雪場／分區：Grandeco Snow Resort、NEKOMA Mountain 北區與南區、赤倉溫泉、赤倉觀光 AKAKAN、妙高杉之原、池之平溫泉、岩原、石打丸山及神樂。

## 功能
- Open-Meteo 逐小時天氣及降雪預測
- 未來 24 小時預測降雪量
- 模式積雪深度、氣溫、風速及降水機率
- 每 3 小時由 GitHub Actions 自動擷取並更新資料
- Cloudflare Pages 公開網站（由 GitHub Repository 觸發部署；需確認 Cloudflare 專案已連結此 Repository）

## 部署
Workflow 位於 `.github/workflows/site.yml`。Push 至 `main`、每 3 小時排程或手動執行 `Snow Monitor refresh and deploy` 時，會重新擷取雪況並提交 `data/latest.json`。Cloudflare Pages 應設定為連結此 Repository 的 `main` 分支，以便在提交後自動部署。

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
