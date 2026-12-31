# VidNom｜片片獸（Android）

> 好片不放過，一口全吞下

貼上影片連結就下載；不認得的網站，用內建瀏覽器打開，聞到影片會告訴你。需要 Android 10 以上。

## 安裝

1. 到 [Releases](https://github.com/j7johnny/VidNom/releases) 下載 `arm64-v8a` 的 APK（近年的手機都是這一種）。
2. 在手機上打開檔案。第一次會要求允許「安裝不明應用程式」。

目前是預覽版，用測試金鑰簽署。之後換成正式金鑰時，可能要先移除舊版再安裝。

影片預設存到「下載/VidNom」，可在設定裡改。

## 使用

- **貼連結**：認得的網站直接「開吃」，不認得的按「去嗅探」。一次貼一大段文字也可以，會自動挑出連結。
- **分享**：在 YouTube 等 App 按「分享」選 VidNom，按一下就開始下載。
- **嗅探**：照平常那樣逛、登入、按播放，右下角會顯示聞到幾支影片。
- **播放清單**：會先列出來讓你勾選，或只要這一支。
- **沒成功的影片**：在詳情按「換格式再試」可以重選畫質，或到「要處理」一次「全部重試」。
- **來源少了幾段**：會先回頭重抓，再用其他畫質的同一段補上，完成後告訴你補了多少。還是補不齊時會保留進度，可以晚點「再補一次」，或選「缺幾段沒關係，先存檔」。
- **匯出與移動**：在片庫按「選取」（或長按影片），影片和字幕會一起複製或搬到你選的資料夾。
- **驗證**：網站要確認真人時，片片獸會請你自己完成，之後自動接著下載。

## 限制

- 有版權保護（DRM）的影片與直播無法下載。
- 不會繞過登入、付費或人工驗證。
- 背景下載受 Android 限制，一天最多約 6 小時；超過會暫停，打開 App 就能接著吃。

## 開發

| 模組 | 內容 | 授權限制 |
|---|---|---|
| `:core` | 介面、嗅探、分段下載、佇列、片庫 | 不可依賴 `:engine-full` 或 GPL 套件，不可寫死網站 |
| `:engine-full` | yt-dlp、FFmpeg | GPL-3.0 |
| `:app` | 組裝成 GitHub 完整版，帶入 `../ytbatch/sites/rules.json` | |

需要 JDK 21 與 Android SDK 37.1。路徑含中文時用 `build.ps1`，它會先複製到純英文路徑再建置：

```powershell
powershell -ExecutionPolicy Bypass -File build.ps1 :core:testDebugUnitTest :app:assembleRelease
```

端到端測試（模擬器要先開好）：

```powershell
python tools/test_server.py <ffmpeg.exe 路徑> <暫存資料夾>
adb reverse tcp:8099 tcp:8099
```

再執行 `:app:connectedDebugAndroidTest`。

正式簽章：在 `android/keystore.properties` 填 `storeFile`、`storePassword`、`keyAlias`、`keyPassword`。沒有這個檔案時會用本機的測試金鑰，只適合預覽版；換金鑰後，舊版可能無法直接更新。

## 授權

Android 版以 [GPL-3.0](LICENSE) 授權。使用 yt-dlp、youtubedl-android、FFmpeg、QuickJS、Python、OkHttp、Jetpack Compose，以及粉圓 Huninn 字型（[SIL OFL 1.1](licenses/Huninn-OFL.txt)）。
