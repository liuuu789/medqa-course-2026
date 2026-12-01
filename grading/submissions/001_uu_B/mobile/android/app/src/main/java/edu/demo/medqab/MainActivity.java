package edu.demo.medqab;
import android.app.Activity;
import android.os.Bundle;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.webkit.WebResourceRequest;
import android.net.Uri;

public class MainActivity extends Activity {
    private WebView web;
    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        web = new WebView(this);
        web.getSettings().setJavaScriptEnabled(true);
        web.getSettings().setDomStorageEnabled(true);
        final Uri allowed = Uri.parse(BuildConfig.API_ORIGIN);
        web.setWebViewClient(new WebViewClient() {
            @Override public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri target = request.getUrl();
                return !allowed.getScheme().equals(target.getScheme())
                    || !allowed.getAuthority().equals(target.getAuthority());
            }
        });
        setContentView(web);
        web.loadUrl(BuildConfig.API_ORIGIN.replaceAll("/+$", "") + "/mobile");
    }
    @Override protected void onDestroy() {
        if (web != null) { web.destroy(); }
        super.onDestroy();
    }
}
