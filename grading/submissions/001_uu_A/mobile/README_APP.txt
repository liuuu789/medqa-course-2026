移动端壳说明（方案 A）
====================

形态：WebView 壳 + 单页 H5（mobile/index.html），不引入 Flutter/原生 SDK。
调用接口：
1. GET  /health        —— 顶部在线状态灯
2. GET  /demo/cases    —— 首屏示例问题
3. POST /ask           —— 聊天问答（JSON: {"question": "..."}）

访问方式：
- 浏览器：http://localhost:8000/mobile
- Android WebView：把 https://<host>/mobile 设为 loadUrl，开启 JS 与网络权限即可。
- iOS WKWebView：同上。

已做适配：viewport-fit=cover、safe-area-inset-bottom、36px 以下触控区、离线/降级提示。
注意：本目录不包含已签名的 APK/IPA；课程验收以“壳可打开并成功调用三个接口”为准。

2026-11-19：新增 mobile/android 原生WebView工程；构建方法见其README。尚未设备验收。
