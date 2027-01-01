package lu.crush.app;

import android.content.ActivityNotFoundException;
import android.content.ComponentName;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.content.pm.ResolveInfo;
import android.graphics.Bitmap;
import android.graphics.Color;
import android.net.ConnectivityManager;
import android.net.NetworkCapabilities;
import android.net.Uri;
import android.os.Bundle;
import android.provider.Settings;
import android.view.View;
import android.webkit.CookieManager;
import android.webkit.GeolocationPermissions;
import android.webkit.PermissionRequest;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.ProgressBar;

import androidx.activity.OnBackPressedCallback;
import androidx.activity.result.ActivityResultLauncher;
import androidx.activity.result.contract.ActivityResultContracts;
import androidx.appcompat.app.AppCompatActivity;
import androidx.browser.customtabs.CustomTabsClient;
import androidx.browser.customtabs.CustomTabsIntent;
import androidx.constraintlayout.widget.ConstraintLayout;
import androidx.core.graphics.Insets;
import androidx.core.splashscreen.SplashScreen;
import androidx.core.view.ViewCompat;
import androidx.core.view.WindowCompat;
import androidx.core.view.WindowInsetsCompat;
import androidx.swiperefreshlayout.widget.SwipeRefreshLayout;

import org.json.JSONException;
import org.json.JSONObject;

import java.net.URISyntaxException;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.HashMap;
import java.util.Locale;
import java.util.Map;
import android.os.Build;

public class MainActivity extends AppCompatActivity {
    private static final String BASE_URL = BuildConfig.BASE_URL;
    private static final String START_URL = BASE_URL + "/en/dashboard/?source=android_app";
    private static final String AUTH_SCHEME = BuildConfig.AUTH_SCHEME;
    private static final String STATE_SIGN_IN = "showSignIn";
    private static final String LOGIN_HANDOFF_URL =
            BASE_URL + "/api/mobile/android/auth/handoff/?redirect_uri=" + Uri.encode(AUTH_SCHEME + "://auth");

    // What the WebView is allowed to load is pinned to the scheme *and* host of
    // BASE_URL: https://crush.lu in production, http://10.0.2.2 for the local
    // flavour (the only cleartext origin in network_security_config.xml).
    private static final Uri BASE_URI = Uri.parse(BASE_URL);
    private static final String BASE_SCHEME = BASE_URI.getScheme() == null
            ? "https" : BASE_URI.getScheme().toLowerCase(Locale.ROOT);
    private static final String BASE_HOST = BASE_URI.getHost() == null
            ? "" : BASE_URI.getHost().toLowerCase(Locale.ROOT);
    private static final int BASE_DEFAULT_PORT = "http".equals(BASE_SCHEME) ? 80 : 443;
    private static final int BASE_PORT = BASE_URI.getPort() == -1
            ? BASE_DEFAULT_PORT : BASE_URI.getPort();

    private WebView webView;
    private ProgressBar progressBar;
    private SwipeRefreshLayout swipeRefresh;
    private View offlineView;
    private View signInView;
    private boolean hasCommittedPage;
    private boolean openingAuthBrowser;
    private ValueCallback<Uri[]> filePathCallback;
    // Held while the OS camera/microphone prompt is up: the WebView's request
    // must stay un-answered until the user decides, then be granted or denied.
    private PermissionRequest pendingCameraRequest;
    // Held while the OS location prompt is up for Crush Cache navigation.
    private GeolocationPermissions.Callback pendingGeolocationCallback;
    private String pendingGeolocationOrigin;

    private final ActivityResultLauncher<Intent> fileChooserLauncher =
            registerForActivityResult(
                    new ActivityResultContracts.StartActivityForResult(),
                    result -> {
                        if (filePathCallback == null) {
                            return;
                        }
                        Uri[] uris = WebChromeClient.FileChooserParams.parseResult(
                                result.getResultCode(), result.getData());
                        filePathCallback.onReceiveValue(uris);
                        filePathCallback = null;
                    });

    private final ActivityResultLauncher<String> notificationPermissionLauncher =
            registerForActivityResult(
                    new ActivityResultContracts.RequestPermission(),
                    isGranted -> {
                        // Optional runtime permission; channel is already registered.
                    });

    private final ActivityResultLauncher<String[]> mediaPermissionLauncher =
            registerForActivityResult(
                    new ActivityResultContracts.RequestMultiplePermissions(),
                    results -> {
                        if (pendingCameraRequest == null) {
                            return;
                        }
                        PermissionRequest request = pendingCameraRequest;
                        pendingCameraRequest = null;
                        resolveMediaPermissionRequest(request);
                    });

    private final ActivityResultLauncher<String[]> locationPermissionLauncher =
            registerForActivityResult(
                    new ActivityResultContracts.RequestMultiplePermissions(),
                    results -> {
                        if (pendingGeolocationCallback == null) {
                            return;
                        }
                        // Android 12+ lets users grant approximate location without precise GPS.
                        boolean granted = checkSelfPermission(android.Manifest.permission.ACCESS_FINE_LOCATION)
                                == PackageManager.PERMISSION_GRANTED
                                || checkSelfPermission(android.Manifest.permission.ACCESS_COARSE_LOCATION)
                                == PackageManager.PERMISSION_GRANTED;
                        pendingGeolocationCallback.invoke(pendingGeolocationOrigin, granted, false);
                        pendingGeolocationCallback = null;
                        pendingGeolocationOrigin = null;
                    });

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        SplashScreen.installSplashScreen(this);
        super.onCreate(savedInstanceState);

        setContentView(R.layout.activity_main);

        WindowCompat.setDecorFitsSystemWindows(getWindow(), false);

        View filler = findViewById(R.id.bottom_system_bar_filler);
        View mainContainer = findViewById(R.id.main_container);

        ViewCompat.setOnApplyWindowInsetsListener(mainContainer, (v, insets) -> {
            Insets systemBars = insets.getInsets(WindowInsetsCompat.Type.systemBars());
            Insets ime = insets.getInsets(WindowInsetsCompat.Type.ime());

            // Set top padding for status bar
            v.setPadding(0, systemBars.top, 0, 0);

            // Set the filler height to match the navigation bar or keyboard
            if (filler != null) {
                // Use the maximum of navigation bar and keyboard height to ensure
                // we don't overlap with either.
                filler.getLayoutParams().height = Math.max(systemBars.bottom, ime.bottom);
                filler.requestLayout();
            }
            return WindowInsetsCompat.CONSUMED;
        });

        webView = findViewById(R.id.web_view);
        progressBar = findViewById(R.id.progress_bar);
        swipeRefresh = findViewById(R.id.swipe_refresh);
        offlineView = findViewById(R.id.offline_view);
        signInView = findViewById(R.id.sign_in_view);
        findViewById(R.id.sign_in_again).setOnClickListener(v -> beginSignIn(BASE_URL + "/en/login/"));

        findViewById(R.id.retry_button).setOnClickListener(v -> loadInternal(webView.getUrl() != null ? webView.getUrl() : START_URL));

        configureWebView();
        configureSwipeRefresh();
        configureBackNavigation();
        maybeRequestNotificationPermission();
        // Create the high-importance channel up front so background pushes,
        // which the system renders via the default_notification_channel_id
        // manifest meta-data, get a heads-up banner instead of a fallback channel.
        MyFirebaseMessagingService.ensureNotificationChannel(this);

        CookieManager.getInstance().setAcceptCookie(true);
        CookieManager.getInstance().setAcceptThirdPartyCookies(webView, true);

        Intent launchIntent = getIntent();
        Uri launchUri = launchIntent != null ? launchIntent.getData() : null;
        String targetUrl = launchIntent != null ? pendingTargetUrl(launchIntent) : null;
        consumeLaunchIntent(launchIntent);
        // A link given up halfway must not catch a later sign-in.
        setAccountLinkReturn(false);

        if (launchUri != null) {
            handleUri(launchUri);
        } else if (targetUrl != null) {
            loadInternal(targetUrl);
        } else if (savedInstanceState != null && savedInstanceState.getBoolean(STATE_SIGN_IN)) {
            showSignIn();
        } else if (savedInstanceState != null) {
            webView.restoreState(savedInstanceState);
            if (webView.getUrl() == null) {
                loadInternal(START_URL);
            }
        } else {
            loadInternal(START_URL);
        }
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        Uri uri = intent.getData();
        String targetUrl = pendingTargetUrl(intent);
        consumeLaunchIntent(intent);
        setIntent(intent);
        if (uri != null) {
            handleUri(uri);
        } else if (targetUrl != null) {
            loadInternal(targetUrl);
        }
    }

    /**
     * Clear one-time navigation payloads from the Activity's Intent once read
     * so a later Activity recreation cannot re-trigger a spent auth callback
     * ({@code crushlu://auth?complete_url=...}) or stale notification target.
     */
    private void consumeLaunchIntent(Intent intent) {
        if (intent == null) {
            return;
        }
        intent.setData(null);
        intent.removeExtra("target_url");
        intent.removeExtra("url");
    }

    @Override
    protected void onResume() {
        super.onResume();
        // A resume can precede a late callback. Never reload or open a tab here.
        openingAuthBrowser = false;
    }

    @Override
    protected void onSaveInstanceState(Bundle outState) {
        super.onSaveInstanceState(outState);
        if (signInView.getVisibility() == View.VISIBLE) {
            outState.putBoolean(STATE_SIGN_IN, true);
        } else if (webView != null) {
            webView.saveState(outState);
        }
    }

    @Override
    protected void onDestroy() {
        if (webView != null) {
            webView.stopLoading();
            if (swipeRefresh != null) {
                swipeRefresh.removeView(webView);
            }
            webView.destroy();
        }
        super.onDestroy();
    }

    private String pendingTargetUrl(Intent intent) {
        String targetUrl = intent.getStringExtra("target_url");
        if (targetUrl == null || targetUrl.isEmpty()) {
            // Background FCM notifications are rendered by the system; tapping
            // them delivers the data payload's raw "url" key as an extra.
            targetUrl = intent.getStringExtra("url");
        }
        if (targetUrl == null || targetUrl.isEmpty()) {
            return null;
        }
        return targetUrl.startsWith("/") ? BASE_URL + targetUrl : targetUrl;
    }

    private void maybeRequestNotificationPermission() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU
                && checkSelfPermission(android.Manifest.permission.POST_NOTIFICATIONS)
                        != PackageManager.PERMISSION_GRANTED) {
            notificationPermissionLauncher.launch(android.Manifest.permission.POST_NOTIFICATIONS);
        }
    }

    private void configureWebView() {
        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setDatabaseEnabled(true);
        settings.setSupportZoom(true);
        settings.setMediaPlaybackRequiresUserGesture(false);
        settings.setGeolocationEnabled(true);
        // The WebView only ever shows our own origin, so it never needs the
        // local filesystem, and setAllowFileAccess still defaults to true below
        // API 30 — which minSdk 26 includes. That default is what would turn an
        // injected file:// URL into data theft. It does not touch uploads:
        // since API 24 a picker cannot hand back a file:// URI at all.
        settings.setAllowFileAccess(false);
        // Content access is deliberately left ON. onShowFileChooser's picker
        // returns content:// URIs for photo uploads ("Upload a profile photo"
        // is in README.md's release checklist), and isInternal() already
        // refuses every scheme but ours before loadUrl — so disabling it would
        // risk that flow for no gain against cross-app scripting.
        settings.setUserAgentString(settings.getUserAgentString() + " CrushLUAndroid/" + BuildConfig.VERSION_NAME);

        webView.setWebViewClient(new CrushWebViewClient());
        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onProgressChanged(WebView view, int newProgress) {
                progressBar.setProgress(newProgress);
                if (newProgress == 100) {
                    progressBar.setVisibility(View.GONE);
                } else {
                    progressBar.setVisibility(View.VISIBLE);
                }
            }

            @Override
            public boolean onShowFileChooser(
                    WebView webView,
                    ValueCallback<Uri[]> filePathCallback,
                    FileChooserParams fileChooserParams
            ) {
                if (MainActivity.this.filePathCallback != null) {
                    MainActivity.this.filePathCallback.onReceiveValue(null);
                }
                MainActivity.this.filePathCallback = filePathCallback;
                try {
                    fileChooserLauncher.launch(fileChooserParams.createIntent());
                } catch (ActivityNotFoundException exception) {
                    MainActivity.this.filePathCallback = null;
                    return false;
                }
                return true;
            }

            @Override
            public void onPermissionRequest(PermissionRequest request) {
                // WebChromeClient's default implementation denies outright, so
                // without this override getUserMedia() in the check-in scanner
                // or in-app WebRTC verification calls fails with NotAllowedError.
                boolean wantsCamera = false;
                boolean wantsAudio = false;
                for (String resource : request.getResources()) {
                    if (PermissionRequest.RESOURCE_VIDEO_CAPTURE.equals(resource)) {
                        wantsCamera = true;
                    } else if (PermissionRequest.RESOURCE_AUDIO_CAPTURE.equals(resource)) {
                        wantsAudio = true;
                    }
                }
                // Only our own pages may reach the camera or microphone; anything
                // else (an embedded third-party frame) is refused.
                if ((!wantsCamera && !wantsAudio) || !isInternal(request.getOrigin())) {
                    request.deny();
                    return;
                }

                List<String> missingPermissions = new ArrayList<>();
                if (wantsCamera
                        && checkSelfPermission(android.Manifest.permission.CAMERA)
                                != PackageManager.PERMISSION_GRANTED) {
                    missingPermissions.add(android.Manifest.permission.CAMERA);
                }
                if (wantsAudio
                        && checkSelfPermission(android.Manifest.permission.RECORD_AUDIO)
                                != PackageManager.PERMISSION_GRANTED) {
                    missingPermissions.add(android.Manifest.permission.RECORD_AUDIO);
                }

                if (missingPermissions.isEmpty()) {
                    resolveMediaPermissionRequest(request);
                    return;
                }

                if (pendingCameraRequest != null) {
                    // A prompt is already up (e.g. Start tapped twice); leaving
                    // the newer request unanswered would wedge the scanner/call.
                    request.deny();
                    return;
                }
                pendingCameraRequest = request;
                mediaPermissionLauncher.launch(missingPermissions.toArray(new String[0]));
            }

            @Override
            public void onPermissionRequestCanceled(PermissionRequest request) {
                if (request.equals(pendingCameraRequest)) {
                    pendingCameraRequest = null;
                }
            }

            @Override
            public void onGeolocationPermissionsShowPrompt(
                    String origin,
                    GeolocationPermissions.Callback callback
            ) {
                // Crush Cache scavenger hunt uses geolocation in the WebView.
                // Only our own internal origins are granted access.
                if (!isInternal(Uri.parse(origin))) {
                    callback.invoke(origin, false, false);
                    return;
                }

                if (checkSelfPermission(android.Manifest.permission.ACCESS_FINE_LOCATION)
                        == PackageManager.PERMISSION_GRANTED
                        || checkSelfPermission(android.Manifest.permission.ACCESS_COARSE_LOCATION)
                        == PackageManager.PERMISSION_GRANTED) {
                    callback.invoke(origin, true, false);
                    return;
                }

                if (pendingGeolocationCallback != null) {
                    callback.invoke(origin, false, false);
                    return;
                }

                pendingGeolocationCallback = callback;
                pendingGeolocationOrigin = origin;
                locationPermissionLauncher.launch(
                        new String[]{
                                android.Manifest.permission.ACCESS_FINE_LOCATION,
                                android.Manifest.permission.ACCESS_COARSE_LOCATION
                        });
            }

            @Override
            public void onGeolocationPermissionsHidePrompt() {
                pendingGeolocationCallback = null;
                pendingGeolocationOrigin = null;
            }
        });
    }

    private void resolveMediaPermissionRequest(PermissionRequest request) {
        boolean wantsCamera = false;
        boolean wantsAudio = false;
        for (String resource : request.getResources()) {
            if (PermissionRequest.RESOURCE_VIDEO_CAPTURE.equals(resource)) {
                wantsCamera = true;
            } else if (PermissionRequest.RESOURCE_AUDIO_CAPTURE.equals(resource)) {
                wantsAudio = true;
            }
        }
        boolean cameraGranted = !wantsCamera
                || checkSelfPermission(android.Manifest.permission.CAMERA)
                        == PackageManager.PERMISSION_GRANTED;
        boolean audioGranted = !wantsAudio
                || checkSelfPermission(android.Manifest.permission.RECORD_AUDIO)
                        == PackageManager.PERMISSION_GRANTED;
        if (!cameraGranted || !audioGranted) {
            // Denying (rather than dropping it) lets the page surface its
            // permission denied message instead of hanging.
            request.deny();
            return;
        }
        List<String> grantedResources = new ArrayList<>();
        if (wantsCamera) {
            grantedResources.add(PermissionRequest.RESOURCE_VIDEO_CAPTURE);
        }
        if (wantsAudio) {
            grantedResources.add(PermissionRequest.RESOURCE_AUDIO_CAPTURE);
        }
        request.grant(grantedResources.toArray(new String[0]));
    }

    private void configureSwipeRefresh() {
        swipeRefresh.setColorSchemeResources(R.color.crush_primary);
        swipeRefresh.setOnRefreshListener(() -> {
            if (webView.getUrl() != null) {
                webView.reload();
            } else {
                loadInternal(START_URL);
            }
        });

        // Disable swipe-to-refresh if the WebView is scrolled down
        webView.getViewTreeObserver().addOnScrollChangedListener(() -> {
            if (webView != null) {
                swipeRefresh.setEnabled(webView.getScrollY() == 0);
            }
        });
    }

    private void configureBackNavigation() {
        getOnBackPressedDispatcher().addCallback(this, new OnBackPressedCallback(true) {
            @Override
            public void handleOnBackPressed() {
                if (webView.canGoBack()) {
                    webView.goBack();
                } else {
                    setEnabled(false);
                    getOnBackPressedDispatcher().onBackPressed();
                }
            }
        });
    }

    private void handleUri(Uri uri) {
        if (AUTH_SCHEME.equals(schemeOf(uri))) {
            // Anything — another app, or a web page, since the scheme's
            // intent-filter is BROWSABLE — can send this. loadInternal() is what
            // decides whether complete_url is ours; an opaque "crushlu:auth?..."
            // has no query to read and would throw here, so check first.
            loadInternal(uri.isHierarchical() ? uri.getQueryParameter("complete_url") : null);
            return;
        }

        if (isInternal(uri)) {
            if (isProviderCallback(uri)) {
                setAccountLinkReturn(false);
            }
            loadInternal(uri.toString());
        } else {
            openExternal(uri);
        }
    }

    /** {@code /accounts/<provider>/login/callback/}, where a provider returns to. */
    private static boolean isProviderCallback(Uri uri) {
        String path = uri.getPath();
        return path != null && path.startsWith("/accounts/") && path.contains("/login/callback/");
    }

    /**
     * A provider's page opened from the WebView, so from a page that links an
     * account ("Connect LuxID"). Signing in never gets here:
     * {@link #startNativeAuth} moves it to the browser before the provider.
     */
    private static boolean isAccountLink(Uri uri) {
        String callback = uri.isHierarchical() ? uri.getQueryParameter("redirect_uri") : null;
        if (callback == null) {
            return false;
        }
        Uri callbackUri = Uri.parse(callback);
        return isInternal(callbackUri) && isProviderCallback(callbackUri);
    }

    /**
     * Whether a provider's return address opens in this app or in the browser.
     *
     * <p>Only the side that began knows the OAuth state. A sign-in begins in
     * the browser, linking an account in the WebView. The manifest leaves the
     * address to the browser; its AccountLinkReturn alias claims it for as long
     * as a link is under way.
     */
    private void setAccountLinkReturn(boolean opensHere) {
        getPackageManager().setComponentEnabledSetting(
                new ComponentName(this, "lu.crush.app.AccountLinkReturn"),
                opensHere
                        ? PackageManager.COMPONENT_ENABLED_STATE_ENABLED
                        : PackageManager.COMPONENT_ENABLED_STATE_DEFAULT,
                PackageManager.DONT_KILL_APP);
    }

    /**
     * Load a URL in the WebView, but only if it is one of ours.
     *
     * <p>MainActivity is exported, so every route into it — the https deep
     * links, the {@code crushlu://auth} callback, the {@code target_url} /
     * {@code url} notification extras — can be forged by any other app on the
     * device. Validation therefore lives here, at the single point that reaches
     * {@link WebView#loadUrl}, rather than at each call site. That keeps
     * {@code javascript:} (which would run against the signed-in crush.lu page
     * currently on screen), {@code file:}, {@code content:} and attacker-owned
     * origins out of a WebView holding the user's session cookies — the
     * cross-app scripting case in Play's Device and Network Abuse policy.
     */
    private void loadInternal(String url) {
        String safeUrl = internalUrlOrNull(url);
        if (safeUrl == null) {
            if (webView.getUrl() != null) {
                // A legitimate page is already on screen; a forged intent must
                // not be able to navigate away from it.
                return;
            }
            // Cold start from a bad intent: show the app rather than nothing.
            safeUrl = START_URL;
        }
        signInView.setVisibility(View.GONE);
        if (!isOnline()) {
            showOffline();
            return;
        }
        offlineView.setVisibility(View.GONE);
        swipeRefresh.setVisibility(View.VISIBLE);
        webView.loadUrl(safeUrl, clientHeaders());
    }

    /** @return {@code url} when {@link #isInternal} accepts it, else {@code null}. */
    private static String internalUrlOrNull(String url) {
        if (url == null) {
            return null;
        }
        String trimmed = url.trim();
        if (trimmed.isEmpty()) {
            return null;
        }
        // WebView's parser strips embedded tabs/newlines and reads "\" as "/"
        // before resolving the host, so a URL carrying them can end up at a
        // different origin than Uri.parse() below sees. Nothing legitimate
        // needs them inside a URL — they arrive percent-encoded.
        for (int i = 0; i < trimmed.length(); i++) {
            char c = trimmed.charAt(i);
            if (c <= ' ' || c == '\\' || c == 0x7f) {
                return null;
            }
        }
        return isInternal(Uri.parse(trimmed)) ? trimmed : null;
    }

    private void beginSignIn(String loginUrl) {
        if (openingAuthBrowser) {
            return;
        }
        if (!startNativeAuth()) {
            // A device without a browser can still use email in the WebView.
            loadInternal(loginUrl);
            return;
        }
        openingAuthBrowser = true;
        // A cold dashboard redirect leaves an empty document even when getUrl()
        // names the dashboard. Put a retry screen behind the tab immediately.
        // On a warm sign-in the member can already return to a usable page.
        if (!hasCommittedPage) {
            showSignIn();
        }
    }

    private void showSignIn() {
        swipeRefresh.setRefreshing(false);
        swipeRefresh.setVisibility(View.GONE);
        progressBar.setVisibility(View.GONE);
        offlineView.setVisibility(View.GONE);
        signInView.setVisibility(View.VISIBLE);
    }

    /**
     * Open the login handoff in a browser that is definitely not us.
     *
     * This used to be a bare {@code openExternal(ACTION_VIEW)}. That is fine
     * only for as long as this app's App Links stay unverified: the handoff URL
     * is {@code https://<appHost>/api/mobile/android/auth/handoff/}, and the
     * manifest claims that host with {@code autoVerify="true"}. The moment
     * assetlinks.json gains its android_app target and verification succeeds,
     * an untargeted ACTION_VIEW can resolve straight back into this activity —
     * which loads the handoff in the WebView, gets bounced to a login page,
     * matches shouldStartNativeAuth again, and loops.
     *
     * A Custom Tab targets a concrete browser package, so it cannot resolve
     * here no matter what this app claims. It is also what RFC 8252 appendix
     * B.1 asks for: an in-app browser tab that shares the system browser's
     * cookie jar and cannot be instrumented by the host app.
     */
    private boolean startNativeAuth() {
        setAccountLinkReturn(false);
        Uri handoff = Uri.parse(LOGIN_HANDOFF_URL);
        String browserPackage = CustomTabsClient.getPackageName(this, null);
        if (browserPackage != null) {
            CustomTabsIntent customTab = new CustomTabsIntent.Builder()
                    .setShowTitle(true)
                    .build();
            customTab.intent.setPackage(browserPackage);
            try {
                customTab.launchUrl(this, handoff);
                return true;
            } catch (ActivityNotFoundException | SecurityException exception) {
                // Fall through to the explicit-browser path below.
            }
        }

        String fallbackBrowser = resolveBrowserPackage();
        if (fallbackBrowser == null) {
            // Nothing to hand this to — a managed or browser-less device.
            // Launching untargeted here would defeat the whole point: with the
            // App Link verified, the system could route it straight back to
            // this activity and start the loop. Report the miss instead and let
            // the caller keep the navigation in the WebView.
            return false;
        }

        Intent intent = new Intent(Intent.ACTION_VIEW, handoff);
        intent.addCategory(Intent.CATEGORY_BROWSABLE);
        intent.setPackage(fallbackBrowser);
        try {
            startActivity(intent);
            return true;
        } catch (ActivityNotFoundException | SecurityException exception) {
            return false;
        }
    }

    /**
     * Any installed browser other than this app.
     *
     * Probes a neutral https URL rather than our own host: once App Links
     * verify, this activity answers for {@code https://<appHost>} and would be
     * the first result for its own domain. Our package is filtered out either
     * way — belt and braces, because picking ourselves is exactly the loop this
     * whole method exists to prevent.
     */
    private String resolveBrowserPackage() {
        Intent probe = new Intent(Intent.ACTION_VIEW, Uri.parse("https://www.example.com"));
        probe.addCategory(Intent.CATEGORY_BROWSABLE);
        for (ResolveInfo candidate : getPackageManager().queryIntentActivities(probe, 0)) {
            if (candidate.activityInfo == null) {
                continue;
            }
            String candidatePackage = candidate.activityInfo.packageName;
            if (candidatePackage != null && !candidatePackage.equals(getPackageName())) {
                return candidatePackage;
            }
        }
        return null;
    }

    /**
     * The only pages that belong in the external auth browser: the login entry
     * points themselves.
     *
     * ``crush_login_required`` bounces to {@code crush_lu:login}
     * ({@code /<lang>/login/}) and allauth's own ``@login_required`` bounces to
     * {@code /accounts/login/}, so both must be here. Everything else under
     * {@code /accounts/} — password reset, email management, connected
     * accounts, the confirm-email landing — is an ordinary signed-in page and
     * has to stay in the WebView, which is where the member's session lives.
     * Matching the whole prefix sent those out to a browser that has a
     * different session, so the flows either dead-ended or silently applied to
     * the wrong context.
     */
    private static final Set<String> AUTH_ENTRY_PATHS =
            new HashSet<>(Arrays.asList("/login/", "/accounts/login/"));

    private boolean shouldStartNativeAuth(Uri uri) {
        // For local testing, allow login in the WebView to test insets/keyboard
        if (BuildConfig.BASE_URL.contains("10.0.2.2")) {
            return false;
        }
        if (!isInternal(uri)) {
            return false;
        }
        String path = normalizeAuthPath(uri.getPath());
        return AUTH_ENTRY_PATHS.contains(path) || isProviderLoginStart(path);
    }

    /**
     * {@code /accounts/<provider>/login/} — the button a signed-out member taps
     * on the in-app signup page ("Continue with LuxID/Google/Apple/...").
     *
     * These have to open the auth browser too. Left in the WebView, the OAuth
     * state is stashed in the WebView's session but the provider redirect
     * leaves for the system browser, so the callback lands somewhere that
     * cannot match it: the member ends up signed in inside a browser and still
     * anonymous in the app, with no crushlu:// callback and no auth code.
     *
     * Deliberately excludes {@code .../login/callback/}, which has one segment
     * more and only ever arrives in the browser that started the flow.
     */
    private static boolean isProviderLoginStart(String path) {
        String trimmed = path.startsWith("/") ? path.substring(1) : path;
        if (trimmed.endsWith("/")) {
            trimmed = trimmed.substring(0, trimmed.length() - 1);
        }
        String[] segments = trimmed.split("/");
        if (segments.length < 3
                || !segments[0].equals("accounts")
                || !segments[segments.length - 1].equals("login")) {
            return false;
        }
        // /accounts/<provider>/login/ for a dedicated provider, and
        // /accounts/oidc/<provider_id>/login/ for one mounted on allauth's
        // generic OIDC provider, which carries an extra segment. Requiring the
        // last segment to be "login" is what keeps .../login/callback/ out.
        return segments.length == 3
                || (segments.length == 4 && segments[1].equals("oidc"));
    }

    /**
     * Drop the i18n language prefix and guarantee a trailing slash, so one
     * short allowlist covers /en/login/, /de/login/ and /fr/login/ without
     * depending on how a given URL happened to be spelled.
     */
    private static String normalizeAuthPath(String rawPath) {
        String path = rawPath == null ? "" : rawPath;
        for (String language : LANGUAGE_PREFIXES) {
            if (path.startsWith(language + "/")) {
                path = path.substring(language.length());
                break;
            }
            if (path.equals(language)) {
                return "/";
            }
        }
        return path.endsWith("/") ? path : path + "/";
    }

    private static final String[] LANGUAGE_PREFIXES = {"/en", "/de", "/fr"};

    /**
     * @return the URI's scheme, lower-cased, or "" if it has none. Schemes are
     *     case-insensitive (RFC 3986) and Uri returns them as written, so an
     *     explicit intent carrying "CrushLu://auth" would otherwise slip past
     *     an exact-case comparison.
     */
    private static String schemeOf(Uri uri) {
        String scheme = uri == null ? null : uri.getScheme();
        return scheme == null ? "" : scheme.toLowerCase(Locale.ROOT);
    }

    private static boolean isInternal(Uri uri) {
        if (uri == null || BASE_HOST.isEmpty()) {
            return false;
        }
        // Scheme is checked as well as host: "javascript:", "file:", "content:"
        // and "intent:" URIs have no host and are rejected here, and an
        // http:// link to our own domain is not a substitute for https://.
        if (!BASE_SCHEME.equals(schemeOf(uri))) {
            return false;
        }
        // Credentials in the authority only ever serve to make a hostile host
        // read as ours ("https://crush.lu@evil.example/").
        if (uri.getUserInfo() != null) {
            return false;
        }
        String host = uri.getHost();
        if (host == null) {
            return false;
        }
        String normalized = host.toLowerCase(Locale.ROOT);
        // Keep release builds inside their configured site. In particular,
        // test.crush.lu must open externally from the production app.
        if (!normalized.equals(BASE_HOST) && !normalized.equals("www." + BASE_HOST)) {
            return false;
        }
        // getHost() drops the port, so match that too — an origin is host *and*
        // port, and nothing of ours is served anywhere but the default one.
        int port = uri.getPort() == -1 ? BASE_DEFAULT_PORT : uri.getPort();
        return port == BASE_PORT;
    }

    private Map<String, String> clientHeaders() {
        Map<String, String> headers = new HashMap<>();
        headers.put("X-Crush-Client", "android-app");
        return headers;
    }

    /**
     * The settings page's "Open notification settings" link is an intent: URI.
     * openExternal() adds CATEGORY_BROWSABLE, which the system notification
     * settings activity does not declare, so that route resolves to nothing.
     * Build the intent natively instead, always for this app's own package
     * (the page's extras are never trusted). Returns false for any other
     * intent: URI so it keeps going through openExternal().
     */
    private boolean openAppNotificationSettings(Uri uri) {
        try {
            Intent parsed = Intent.parseUri(uri.toString(), Intent.URI_INTENT_SCHEME);
            if (!Settings.ACTION_APP_NOTIFICATION_SETTINGS.equals(parsed.getAction())) {
                return false;
            }
        } catch (URISyntaxException exception) {
            return false;
        }
        Intent intent = new Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS)
                .putExtra(Settings.EXTRA_APP_PACKAGE, getPackageName());
        try {
            startActivity(intent);
        } catch (ActivityNotFoundException | SecurityException exception) {
            // No settings screen to show; nothing more to do.
        }
        return true;
    }

    private void openExternal(Uri uri) {
        Intent intent;
        if ("intent".equals(uri.getScheme())) {
            try {
                intent = Intent.parseUri(uri.toString(), Intent.URI_INTENT_SCHEME);
                // A web page must not be able to target internal components.
                intent.setComponent(null);
                intent.setSelector(null);
            } catch (URISyntaxException exception) {
                return;
            }
        } else {
            intent = new Intent(Intent.ACTION_VIEW, uri);
        }
        intent.addCategory(Intent.CATEGORY_BROWSABLE);
        try {
            startActivity(intent);
        } catch (ActivityNotFoundException | SecurityException exception) {
            // No installed app handles this link, or a parsed intent: URI asked
            // for something this app isn't permitted to launch (e.g. an
            // ACTION_CALL that needs CALL_PHONE). Dropping it beats crashing.
        }
    }

    private void showOffline() {
        signInView.setVisibility(View.GONE);
        progressBar.setVisibility(View.GONE);
        swipeRefresh.setRefreshing(false);
        swipeRefresh.setVisibility(View.GONE);
        offlineView.setVisibility(View.VISIBLE);
    }

    private boolean isOnline() {
        ConnectivityManager manager = getSystemService(ConnectivityManager.class);
        if (manager == null) {
            return true;
        }
        NetworkCapabilities capabilities = manager.getNetworkCapabilities(manager.getActiveNetwork());
        return capabilities != null
                && (capabilities.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR)
                || capabilities.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)
                || capabilities.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET));
    }

    private final class CrushWebViewClient extends WebViewClient {
        @Override
        public void onPageCommitVisible(WebView view, String url) {
            if (signInView.getVisibility() != View.VISIBLE && internalUrlOrNull(url) != null) {
                hasCommittedPage = true;
            }
        }

        @Override
        public void onPageFinished(WebView view, String url) {
            swipeRefresh.setRefreshing(false);
            CookieManager.getInstance().flush();
            registerFcmTokenIfAuthenticated();
        }

        @Override
        public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
            return handleNavigation(request.getUrl());
        }

        @Override
        public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
            if (request.isForMainFrame()) {
                showOffline();
            }
        }

        @Override
        public void onReceivedHttpError(WebView view, WebResourceRequest request, WebResourceResponse errorResponse) {
            // onReceivedError only fires for network-level failures; a main-document
            // 5xx (origin/proxy outage) surfaces here instead. Show the offline view
            // rather than leaving the raw server error page in the WebView. 4xx pages
            // (e.g. a 404) carry real content, so they are left to render normally.
            if (request.isForMainFrame() && errorResponse.getStatusCode() >= 500) {
                showOffline();
            }
        }

        private boolean handleNavigation(Uri uri) {
            String scheme = schemeOf(uri);
            if (AUTH_SCHEME.equals(scheme)) {
                handleUri(uri);
                return true;
            }
            if (scheme.equals("intent") && openAppNotificationSettings(uri)) {
                return true;
            }
            if (scheme.equals("tel") || scheme.equals("mailto") || scheme.equals("whatsapp") || scheme.equals("intent")) {
                openExternal(uri);
                return true;
            }
            if (shouldStartNativeAuth(uri)) {
                beginSignIn(uri.toString());
                return true;
            }
            if (isInternal(uri)) {
                loadInternal(uri.toString());
                return true;
            }
            if (isAccountLink(uri)) {
                setAccountLinkReturn(true);
            }
            openExternal(uri);
            return true;
        }
    }

    private void registerFcmTokenIfAuthenticated() {
        // Firebase caches per sender and refreshes rotated tokens. A separate
        // app cache could keep a token from a previous Firebase project after an update.
        com.google.firebase.messaging.FirebaseMessaging.getInstance().getToken()
            .addOnCompleteListener(task -> {
                if (!task.isSuccessful() || task.getResult() == null) {
                    android.util.Log.w("CrushFCM", "Token unavailable. Retrying on next page load.");
                    return;
                }
                if (!isDestroyed() && !isFinishing() && internalUrlOrNull(webView.getUrl()) != null) {
                    injectTokenRegistrationScript(task.getResult());
                }
            });
    }

    private void injectTokenRegistrationScript(String token) {
        String deviceId = android.provider.Settings.Secure.getString(
                getContentResolver(), android.provider.Settings.Secure.ANDROID_ID);

        JSONObject payload = new JSONObject();
        try {
            payload.put("registrationToken", token);
            payload.put("packageName", BuildConfig.APPLICATION_ID);
            payload.put("deviceId", deviceId == null ? "" : deviceId);
            payload.put("deviceName", Build.MANUFACTURER + " " + Build.MODEL);
            payload.put("appVersion", BuildConfig.VERSION_NAME);
            payload.put("appBuild", String.valueOf(BuildConfig.VERSION_CODE));
            payload.put("systemVersion", "Android " + Build.VERSION.RELEASE);
        } catch (JSONException exception) {
            return;
        }

        // The values reach the page as one JSON string literal that
        // JSONObject.quote() escapes in full, so nothing interpolated below can
        // close the quote and become script. (Escaping only ' by hand, as this
        // did, leaves backslashes and newlines to break out.)
        // sessionStorage persists across multi-page navigations within the
        // WebView session so we do not re-POST on every page load after the
        // token is registered once. Note: CSRF_COOKIE_HTTPONLY = True hides
        // csrftoken from document.cookie, and register_android_device is
        // @csrf_exempt, so never short-circuit when csrfToken is empty.
        String js = "(function() { " +
            "  if (window.location.origin !== " + JSONObject.quote(BASE_URL) + ") return; " +
            "  var data = JSON.parse(" + JSONObject.quote(payload.toString()) + "); " +
            "  var storageKey = 'crush_fcm_token_registered'; " +
            "  var path = window.location.pathname || ''; " +
            "  if (path.indexOf('/login/') !== -1 || path.indexOf('/logout/') !== -1) { " +
            "    try { sessionStorage.removeItem(storageKey); } catch (e) {} " +
            "    return; " +
            "  } " +
            "  try { " +
            "    if (window.FCM_TOKEN_REGISTERED === data.registrationToken || sessionStorage.getItem(storageKey) === data.registrationToken) return; " +
            "  } catch (e) { " +
            "    if (window.FCM_TOKEN_REGISTERED === data.registrationToken) return; " +
            "  } " +
            "  var csrfToken = ''; " +
            "  var meta = document.querySelector('meta[name=\"csrf-token\"]'); " +
            "  var input = document.querySelector('input[name=\"csrfmiddlewaretoken\"]'); " +
            "  if (meta && meta.content) { " +
            "    csrfToken = meta.content; " +
            "  } else if (input && input.value) { " +
            "    csrfToken = input.value; " +
            "  } else { " +
            "    var parts = document.cookie.split('; '); " +
            "    for (var i = 0; i < parts.length; i++) { " +
            "      if (parts[i].indexOf('csrftoken=') === 0) { " +
            "        csrfToken = parts[i].substring(10); " +
            "        break; " +
            "      } " +
            "    } " +
            "  } " +
            "  fetch('/api/mobile/android/devices/register/', { " +
            "    method: 'POST', " +
            "    headers: { " +
            "      'Content-Type': 'application/json', " +
            "      'X-CSRFToken': csrfToken " +
            "    }, " +
            "    body: JSON.stringify(data) " +
            "  }) " +
            "  .then(function(res) { return (res.ok && !res.redirected) ? res.json() : null; }) " +
            "  .then(function(res) { " +
            "    if (res && res.success) { " +
            "      window.FCM_TOKEN_REGISTERED = data.registrationToken; " +
            "      try { sessionStorage.setItem(storageKey, data.registrationToken); } catch (e) {} " +
            "      console.log('FCM token registered'); " +
            "    } " +
            "  }) " +
            "  .catch(function(err) { console.error('FCM registration error', err); }); " +
            "})();";

        webView.evaluateJavascript(js, null);
    }
}
