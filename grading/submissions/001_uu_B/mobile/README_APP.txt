移动端壳说明（方案 B）
====================

形态：WebView 壳 + 单页 H5（mobile/index.html）。
调用接口：
1. GET  /health      —— 在线状态
2. GET  /demo/cases  —— 示例问题
3. POST /ask         —— RAG 问答（返回 answer / evidence / timings / mode）

访问：http://localhost:8001/mobile
Android WebView 使用 loadUrl("http://<host>:8001/mobile")；iOS WKWebView 同理。
已适配 safe-area、触控尺寸、降级提示；不包含签名 APK/IPA。

2026-11-19：新增 mobile/android 原生WebView工程；构建方法见其README。尚未设备验收。
