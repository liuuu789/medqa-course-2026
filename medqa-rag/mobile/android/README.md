# Android WebView 壳
新增的是可构建工程源码，尚未在真实SDK构建/安装/签名，不冒称APP通过。
环境：JDK17、Android SDK35、Gradle8.9；AGP8.7.3。未附Gradle wrapper。
在Trae终端进入本目录：
    gradle assembleDebug -PapiOrigin=https://你的服务地址
服务地址由构建参数集中注入。安装debug APK后，验证状态、示例题和问答，
核对 /health、/demo/cases、/ask 返回值并补设备截图。
允许开发HTTP；正式环境用受信HTTPS，不绕过证书错误。
WebView只允许配置服务的同源页面导航，不添加JavaScript原生桥。
