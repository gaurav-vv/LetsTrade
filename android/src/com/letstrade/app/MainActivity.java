package com.letstrade.app;

import android.app.Activity;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Bundle;
import android.os.Message;
import android.provider.Settings;
import android.speech.tts.TextToSpeech;
import android.webkit.CookieManager;
import android.webkit.JavascriptInterface;
import android.webkit.PermissionRequest;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import java.util.Locale;

/** LetsTrade phone app: a full-screen window onto your LetsTrade server. Only that server loads inside the app. */
public class MainActivity extends Activity {
    static final String HOST = BuildConfig.HOST;
    static final String HOME = "https://" + HOST + "/";
    static final String OFFLINE = "<html><body style=\"margin:0;height:100vh;display:flex;align-items:center;justify-content:center;"
            + "background:#0b1220;color:#e8eefc;font-family:sans-serif;text-align:center\"><div><h2>Can't reach LetsTrade</h2>"
            + "<p style=\"color:#9fb0cc\">Check your internet connection.</p><a href=\"" + HOME + "\" style=\"display:inline-block;margin-top:12px;"
            + "padding:14px 32px;border-radius:999px;background:#00b386;color:#fff;text-decoration:none;font-weight:bold\">Try again</a></div></body></html>";
    private WebView web;
    private TextToSpeech tts;
    private boolean ttsReady = false;
    private PermissionRequest pendingMic;
    private static final int MIC_CODE = 7;
    private static final int ASK_CODE = 8;

    /** Octo AI's voice: lets the page speak with the phone's own text-to-speech (only our own server is ever loaded). */
    public class Speech {
        @JavascriptInterface
        public void speak(String text, String lang) {
            if (!ttsReady || text == null) return;
            Locale loc = lang != null && lang.startsWith("hi") ? new Locale("hi", "IN") : new Locale("en", "IN");
            if (tts.isLanguageAvailable(loc) >= TextToSpeech.LANG_AVAILABLE) tts.setLanguage(loc);
            tts.speak(text.length() > 3500 ? text.substring(0, 3500) : text, TextToSpeech.QUEUE_FLUSH, null, "octo");
        }

        @JavascriptInterface
        public void stop() {
            if (ttsReady) tts.stop();
        }

        /** "granted", "ask" (Android will show its prompt) or "blocked" (denied with "don't ask again": settings only). */
        @JavascriptInterface
        public String micState() {
            if (checkSelfPermission(android.Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) return "granted";
            boolean asked = getPreferences(MODE_PRIVATE).getBoolean("mic_asked", false);
            return asked && !shouldShowRequestPermissionRationale(android.Manifest.permission.RECORD_AUDIO) ? "blocked" : "ask";
        }

        /** Shows Android's microphone prompt; the answer goes back to the page as window.ltMicResult(state). */
        @JavascriptInterface
        public void askMic() {
            runOnUiThread(() -> {
                if (checkSelfPermission(android.Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) micResult("granted");
                else requestPermissions(new String[]{android.Manifest.permission.RECORD_AUDIO}, ASK_CODE);
            });
        }

        /** This app's page in Android settings (where a blocked microphone can be turned back on). */
        @JavascriptInterface
        public void openSettings() {
            runOnUiThread(() -> {
                try {
                    startActivity(new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.fromParts("package", getPackageName(), null)));
                } catch (Exception ignored) {
                    // no settings screen on this phone
                }
            });
        }
    }

    private void micResult(String state) {
        web.evaluateJavascript("window.ltMicResult && window.ltMicResult('" + state + "')", null);
    }

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().setStatusBarColor(0xFF0B1220);
        getWindow().setNavigationBarColor(0xFF0B1220);
        web = new WebView(this);
        web.setBackgroundColor(0xFF0B1220);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);            // watchlist, alerts, theme are saved in localStorage
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        s.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        s.setSupportMultipleWindows(true);
        s.setUserAgentString(s.getUserAgentString() + " LetsTradeApp/" + BuildConfig.VERSION);
        s.setMediaPlaybackRequiresUserGesture(false);
        CookieManager.getInstance().setAcceptCookie(true);
        tts = new TextToSpeech(this, status -> ttsReady = status == TextToSpeech.SUCCESS);
        web.addJavascriptInterface(new Speech(), "LTSpeech");

        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
                return openOutside(r.getUrl());
            }

            @Override
            public void onReceivedError(WebView v, WebResourceRequest r, WebResourceError e) {
                if (r.isForMainFrame()) v.loadDataWithBaseURL(null, OFFLINE, "text/html", "utf-8", null);
            }

            @Override
            public void onPageFinished(WebView v, String url) {
                CookieManager.getInstance().flush();  // keep the login after the app is closed
            }
        });
        // links that open a new tab (IPO registrar / BSE / NSE pages) go to the phone's browser
        web.setWebChromeClient(new WebChromeClient() {
            // microphone for Octo AI voice: only for our own server, after Android's own permission prompt
            @Override
            public void onPermissionRequest(PermissionRequest req) {
                Uri o = req.getOrigin();
                boolean ours = o != null && "https".equals(o.getScheme()) && HOST.equals(o.getHost());
                boolean mic = false;
                for (String r : req.getResources()) if (PermissionRequest.RESOURCE_AUDIO_CAPTURE.equals(r)) mic = true;
                if (!ours || !mic) { req.deny(); return; }
                if (checkSelfPermission(android.Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
                    req.grant(new String[]{PermissionRequest.RESOURCE_AUDIO_CAPTURE});
                } else {
                    pendingMic = req;
                    requestPermissions(new String[]{android.Manifest.permission.RECORD_AUDIO}, MIC_CODE);
                }
            }

            @Override
            public boolean onCreateWindow(WebView v, boolean dialog, boolean user, Message msg) {
                WebView tmp = new WebView(MainActivity.this);
                tmp.setWebViewClient(new WebViewClient() {
                    @Override
                    public boolean shouldOverrideUrlLoading(WebView w, WebResourceRequest r) {
                        launch(r.getUrl());
                        return true;
                    }
                });
                ((WebView.WebViewTransport) msg.obj).setWebView(tmp);
                msg.sendToTarget();
                return true;
            }
        });
        setContentView(web);
        if (state == null || web.restoreState(state) == null) web.loadUrl(HOME);
    }

    /** true = handled outside the app (other sites open in the browser). */
    private boolean openOutside(Uri u) {
        if ("https".equals(u.getScheme()) && HOST.equals(u.getHost())) return false;
        launch(u);
        return true;
    }

    private void launch(Uri u) {
        try {
            startActivity(new Intent(Intent.ACTION_VIEW, u));
        } catch (Exception ignored) {
            // no app can open this link
        }
    }

    @Override
    protected void onSaveInstanceState(Bundle out) {
        super.onSaveInstanceState(out);
        web.saveState(out);
    }

    @Override
    @SuppressWarnings("deprecation")
    public void onBackPressed() {
        if (web.canGoBack()) web.goBack();
        else super.onBackPressed();
    }

    @Override
    public void onRequestPermissionsResult(int code, String[] perms, int[] res) {
        super.onRequestPermissionsResult(code, perms, res);
        if (code != MIC_CODE && code != ASK_CODE) return;
        getPreferences(MODE_PRIVATE).edit().putBoolean("mic_asked", true).apply();
        boolean ok = res.length > 0 && res[0] == PackageManager.PERMISSION_GRANTED;
        if (code == ASK_CODE) {
            micResult(ok ? "granted" : new Speech().micState());
            return;
        }
        if (pendingMic == null) return;
        if (ok) pendingMic.grant(new String[]{PermissionRequest.RESOURCE_AUDIO_CAPTURE});
        else pendingMic.deny();
        pendingMic = null;
    }

    @Override
    protected void onDestroy() {
        if (tts != null) tts.shutdown();
        super.onDestroy();
    }

    @Override
    protected void onPause() {
        super.onPause();
        if (ttsReady) tts.stop();
        CookieManager.getInstance().flush();
    }
}
