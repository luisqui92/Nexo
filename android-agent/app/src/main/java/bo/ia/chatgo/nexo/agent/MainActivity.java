package bo.ia.chatgo.nexo.agent;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.net.Uri;
import android.net.http.SslError;
import android.os.Build;
import android.os.Bundle;
import android.view.Gravity;
import android.view.View;
import android.view.WindowInsets;
import android.view.WindowManager;
import android.webkit.CookieManager;
import android.webkit.PermissionRequest;
import android.webkit.SslErrorHandler;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;

public final class MainActivity extends Activity {
    // Fixed, documented pilot origin. No configurable URL or embedded credentials.
    private static final String HOST = "app.chatgo.ia.bo";
    private static final String START = "https://" + HOST + "/#inicio";
    private static final int MIC = 21, PICK = 22;
    private WebView web;
    private LinearLayout offline;
    private PermissionRequest pendingMic;
    private ValueCallback<Uri[]> pendingFiles;

    private static boolean trusted(Uri u) {
        return u != null && "https".equalsIgnoreCase(u.getScheme())
            && HOST.equalsIgnoreCase(u.getHost())
            && u.getUserInfo() == null && (u.getPort() == -1 || u.getPort() == 443);
    }

    private boolean trustedPage() {
        return web != null && web.getUrl() != null && trusted(Uri.parse(web.getUrl()));
    }

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(Color.rgb(246,247,244));
        root.setOnApplyWindowInsetsListener((v,insets) -> {
            if (Build.VERSION.SDK_INT >= 30) {
                android.graphics.Insets i = insets.getInsets(WindowInsets.Type.systemBars()
                    | WindowInsets.Type.displayCutout() | WindowInsets.Type.ime());
                v.setPadding(i.left,i.top,i.right,i.bottom);
            } else {
                v.setPadding(insets.getSystemWindowInsetLeft(),insets.getSystemWindowInsetTop(),
                    insets.getSystemWindowInsetRight(),insets.getSystemWindowInsetBottom());
            }
            return insets;
        });
        web = new WebView(this);
        web.setBackgroundColor(Color.rgb(246,247,244));
        root.addView(web,new FrameLayout.LayoutParams(-1,-1));
        offline = new LinearLayout(this);
        offline.setOrientation(LinearLayout.VERTICAL);
        offline.setGravity(Gravity.CENTER);
        offline.setPadding(48,48,48,48);
        offline.setBackgroundColor(Color.rgb(246,247,244));
        TextView title = new TextView(this);
        title.setText("Nexo Agente");
        title.setTextSize(28);
        title.setTextColor(Color.rgb(22,77,69));
        TextView hint = new TextView(this);
        hint.setGravity(Gravity.CENTER);
        hint.setText("No se pudo conectar al servidor seguro. Verificá tu conexión y volvé a intentar.");
        Button retry = new Button(this);
        retry.setText("Reintentar");
        retry.setOnClickListener(v -> load());
        offline.addView(title);
        offline.addView(hint);
        offline.addView(retry);
        root.addView(offline,new FrameLayout.LayoutParams(-1,-1));
        offline.setVisibility(View.GONE);
        setContentView(root);
        root.requestApplyInsets();

        WebView.setWebContentsDebuggingEnabled(false);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        s.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        s.setSupportMultipleWindows(false);
        s.setJavaScriptCanOpenWindowsAutomatically(false);
        s.setGeolocationEnabled(false);
        s.setSafeBrowsingEnabled(true);
        CookieManager.getInstance().setAcceptCookie(true);
        CookieManager.getInstance().setAcceptThirdPartyCookies(web,false);

        web.setWebViewClient(new WebViewClient() {
            @Override public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                if (trusted(request.getUrl())) return false;
                if (request.isForMainFrame() && request.hasGesture()
                    && "https".equalsIgnoreCase(request.getUrl().getScheme())) {
                    try {
                        startActivity(new Intent(Intent.ACTION_VIEW,request.getUrl())
                            .addCategory(Intent.CATEGORY_BROWSABLE));
                    } catch (Exception ignored) {}
                }
                return true;
            }
            @Override public void onReceivedSslError(WebView view,SslErrorHandler handler,SslError error) {
                handler.cancel(); // never bypass certificate validation
                if (error.getUrl() != null && trusted(Uri.parse(error.getUrl()))) showOffline();
            }
            @Override public void onReceivedError(WebView view,WebResourceRequest req,WebResourceError error) {
                if (req.isForMainFrame()) showOffline();
            }
            @Override public void onReceivedHttpError(WebView view,WebResourceRequest req,WebResourceResponse error) {
                if (req.isForMainFrame() && error.getStatusCode()>=500) showOffline();
            }
        });
        web.setWebChromeClient(new WebChromeClient() {
            @Override public void onPermissionRequest(PermissionRequest req) {
                runOnUiThread(() -> {
                    String[] resources=req.getResources();
                    if (!trusted(req.getOrigin()) || !trustedPage() || resources.length!=1
                        || !PermissionRequest.RESOURCE_AUDIO_CAPTURE.equals(resources[0])) {
                        req.deny(); return;
                    }
                    if (checkSelfPermission(Manifest.permission.RECORD_AUDIO)==PackageManager.PERMISSION_GRANTED) {
                        req.grant(new String[]{PermissionRequest.RESOURCE_AUDIO_CAPTURE});
                    } else if (pendingMic==null) {
                        pendingMic=req;
                        requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO},MIC);
                    } else req.deny();
                });
            }
            @Override public void onPermissionRequestCanceled(PermissionRequest req) {
                if (pendingMic==req) pendingMic=null;
            }
            @Override public boolean onShowFileChooser(WebView view,ValueCallback<Uri[]> callback,
                                                       FileChooserParams params) {
                // For pilot, system picker only. No broad storage permission.
                if (!trustedPage()) { callback.onReceiveValue(null); return true; }
                if (pendingFiles!=null) pendingFiles.onReceiveValue(null);
                pendingFiles=callback;
                Intent pick=new Intent(Intent.ACTION_OPEN_DOCUMENT);
                pick.addCategory(Intent.CATEGORY_OPENABLE);
                pick.setType("*/*");
                pick.putExtra(Intent.EXTRA_MIME_TYPES,new String[]{"image/jpeg","image/png","image/webp",
                    "audio/*","application/pdf"});
                pick.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
                try { startActivityForResult(pick,PICK); }
                catch (Exception e) { pendingFiles.onReceiveValue(null);pendingFiles=null; }
                return true;
            }
        });
        web.setDownloadListener((url,agent,disposition,mime,length) ->
            Toast.makeText(this,"Descarga de archivos: usá el panel web en Chrome.",Toast.LENGTH_LONG).show());
        load();
    }

    private void load() {
        offline.setVisibility(View.GONE);
        web.loadUrl(START);
    }
    private void showOffline() { if (offline!=null) offline.setVisibility(View.VISIBLE); }

    @Override public void onRequestPermissionsResult(int code,String[] permissions,int[] results) {
        super.onRequestPermissionsResult(code,permissions,results);
        if (code==MIC && pendingMic!=null) {
            PermissionRequest req=pendingMic;pendingMic=null;
            if (results.length==1 && results[0]==PackageManager.PERMISSION_GRANTED
                && trusted(req.getOrigin()) && trustedPage()) {
                req.grant(new String[]{PermissionRequest.RESOURCE_AUDIO_CAPTURE});
            } else req.deny();
        }
    }
    @Override protected void onActivityResult(int code,int result,Intent data) {
        super.onActivityResult(code,result,data);
        if (code==PICK && pendingFiles!=null) {
            ValueCallback<Uri[]> callback=pendingFiles;pendingFiles=null;
            Uri selected=result==RESULT_OK && data!=null ? data.getData():null;
            callback.onReceiveValue(selected!=null && "content".equals(selected.getScheme())
                && trustedPage() ? new Uri[]{selected}:null);
        }
    }
    @Override public void onBackPressed() {
        if (web!=null && web.canGoBack()) { web.goBack();return; }
        new AlertDialog.Builder(this).setMessage("¿Salir de Nexo? Terminá la grabación antes de salir.")
            .setNegativeButton("Cancelar",null).setPositiveButton("Salir",(d,w)->finish()).show();
    }
    @Override protected void onDestroy() {
        if (pendingMic!=null) { pendingMic.deny();pendingMic=null; }
        if (pendingFiles!=null) { pendingFiles.onReceiveValue(null);pendingFiles=null; }
        CookieManager.getInstance().flush();
        if (web!=null) { web.stopLoading();web.destroy();web=null; }
        super.onDestroy();
    }
}
