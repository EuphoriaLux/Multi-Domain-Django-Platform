import CoreLocation
import PassKit
import SafariServices
import SwiftUI
import WebKit

/// Message-handler name used to ferry the downloaded .pkpass bytes (base64)
/// from the WKWebView's JS fetch back into Swift. Declared here so the
/// Coordinator registration and the injected JS stay in sync.
private let pkpassMessageName = "pkpassDownload"

/// Message-handler name used to bridge W3C navigator.geolocation calls from
/// inside the WKWebView to the native CLLocationManager.
private let locationMessageName = "crushLocation"

private let locationBridgeScript = """
(function () {
    if (!window.webkit || !window.webkit.messageHandlers || !window.webkit.messageHandlers.crushLocation) {
        return;
    }
    var watchCallbacks = {};
    var nextWatchId = 1;

    window.__crushLocationSuccess = function (id, pos) {
        var cb = watchCallbacks[id];
        if (cb && typeof cb.success === 'function') {
            try { cb.success(pos); } catch (e) { console.error('crushLocation success error', e); }
        }
    };

    window.__crushLocationError = function (id, err) {
        var cb = watchCallbacks[id];
        if (cb && typeof cb.error === 'function') {
            try { cb.error(err); } catch (e) { console.error('crushLocation error callback error', e); }
        }
    };

    // The page installs window.__crushHeadingUpdate only when it shows a
    // compass (cache-play.js attachCompass). Tell the app when that happens,
    // so the heading sensor runs only for a page that consumes it.
    var headingHook = null;
    try {
        Object.defineProperty(window, '__crushHeadingUpdate', {
            configurable: true,
            get: function () { return headingHook; },
            set: function (fn) {
                headingHook = typeof fn === 'function' ? fn : null;
                window.webkit.messageHandlers.crushLocation.postMessage({
                    action: "headingConsumer",
                    enabled: headingHook !== null
                });
            }
        });
    } catch (e) {}
    // didCommit resets native state, but a page restored from the
    // back-forward cache keeps its hook without setting it again.
    window.addEventListener('pageshow', function (e) {
        if (e.persisted && headingHook !== null) {
            window.webkit.messageHandlers.crushLocation.postMessage({
                action: "headingConsumer",
                enabled: true
            });
        }
    });

    var customGeolocation = {
        getCurrentPosition: function (success, error, options) {
            var id = nextWatchId++;
            watchCallbacks[id] = {
                success: function (pos) {
                    delete watchCallbacks[id];
                    if (typeof success === 'function') success(pos);
                },
                error: function (err) {
                    delete watchCallbacks[id];
                    if (typeof error === 'function') error(err);
                }
            };
            window.webkit.messageHandlers.crushLocation.postMessage({
                action: "getCurrentPosition",
                id: id,
                options: options || {}
            });
        },
        watchPosition: function (success, error, options) {
            var id = nextWatchId++;
            watchCallbacks[id] = { success: success, error: error };
            window.webkit.messageHandlers.crushLocation.postMessage({
                action: "watchPosition",
                id: id,
                options: options || {}
            });
            return id;
        },
        clearWatch: function (id) {
            delete watchCallbacks[id];
            window.webkit.messageHandlers.crushLocation.postMessage({
                action: "clearWatch",
                id: id
            });
        }
    };

    try {
        Object.defineProperty(navigator, 'geolocation', {
            value: customGeolocation,
            configurable: true,
            writable: true
        });
    } catch (e) {
        try {
            navigator.geolocation.getCurrentPosition = customGeolocation.getCurrentPosition;
            navigator.geolocation.watchPosition = customGeolocation.watchPosition;
            navigator.geolocation.clearWatch = customGeolocation.clearWatch;
        } catch (e2) {}
    }
})();
"""

struct CrushWebView: UIViewRepresentable {
    @ObservedObject var appState: AppState

    func makeCoordinator() -> Coordinator {
        Coordinator(appState: appState)
    }

    func makeUIView(context: Context) -> WKWebView {
        let configuration = WKWebViewConfiguration()
        configuration.websiteDataStore = .default()
        // Bridge for ferrying the .pkpass bytes (base64) from an in-page JS
        // fetch back to Swift. Fetching inside the web view is what lets the
        // download carry the authenticated session cookie — a plain
        // URLSession.shared request would arrive unauthenticated.
        configuration.userContentController.add(context.coordinator, name: pkpassMessageName)
        configuration.userContentController.add(context.coordinator, name: locationMessageName)

        let locationScript = WKUserScript(
            source: locationBridgeScript,
            injectionTime: .atDocumentStart,
            forMainFrameOnly: true
        )
        configuration.userContentController.addUserScript(locationScript)

        configuration.allowsInlineMediaPlayback = true
        // The scanner's <video> is fed by a MediaStream and started from inside a
        // promise chain, so the tap's user-gesture no longer counts by the time
        // play() runs. Mirrors setMediaPlaybackRequiresUserGesture(false) on Android.
        configuration.mediaTypesRequiringUserActionForPlayback = []

        let webView = WKWebView(frame: .zero, configuration: configuration)
        webView.navigationDelegate = context.coordinator
        webView.uiDelegate = context.coordinator
        webView.allowsBackForwardNavigationGestures = true
        webView.customUserAgent = "Mozilla/5.0 AppleWebKit/605.1.15 CrushLUApp/\(NativeBridge.appVersion)"

        context.coordinator.webView = webView
        context.coordinator.locationBridge = NativeLocationBridge(webView: webView)
        context.coordinator.load(appState.navigation)
        context.coordinator.registerForNativeEvents()
        return webView
    }

    func updateUIView(_ webView: WKWebView, context: Context) {
        context.coordinator.load(appState.navigation)
    }

    final class Coordinator: NSObject, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler, PKAddPassesViewControllerDelegate {
        weak var webView: WKWebView?
        var locationBridge: NativeLocationBridge?
        private let appState: AppState
        private var lastHandledRequestID: UUID?
        private var nativeAuthSession: NativeAuthSession?
        private var preparingPhoneLink = false
        #if CRUSH_STAGING
        private var signInNavigation: WKNavigation?
        #endif
        private var observers: [NSObjectProtocol] = []

        init(appState: AppState) {
            self.appState = appState
        }

        deinit {
            observers.forEach(NotificationCenter.default.removeObserver)
        }

        func registerForNativeEvents() {
            let tokenObserver = NotificationCenter.default.addObserver(
                forName: .didUpdateAPNSToken,
                object: nil,
                queue: .main
            ) { [weak self] _ in
                guard let webView = self?.webView else { return }
                NativeBridge.syncNotificationPermission(in: webView)
            }
            observers.append(tokenObserver)

            let pauseLocationObserver = NotificationCenter.default.addObserver(
                forName: UIApplication.willResignActiveNotification,
                object: nil,
                queue: .main
            ) { [weak self] _ in
                self?.locationBridge?.pauseForInactiveApp()
            }
            observers.append(pauseLocationObserver)

            let resumeLocationObserver = NotificationCenter.default.addObserver(
                forName: UIApplication.didBecomeActiveNotification,
                object: nil,
                queue: .main
            ) { [weak self] _ in
                self?.locationBridge?.resumeForActiveApp()
                #if CRUSH_STAGING
                AppDelegate.refreshPushAuthorization()
                #endif
            }
            observers.append(resumeLocationObserver)
        }

        func load(_ navigation: NavigationRequest) {
            // Keyed on the request id, never the URL. The Coordinator now lives
            // for the whole process (the view is no longer rebuilt via .id), so
            // a URL-keyed guard would permanently swallow every repeat
            // navigation to a URL already visited — including the fixed push
            // deep links, which repeat by design.
            guard lastHandledRequestID != navigation.id, let webView else { return }
            guard isInternal(navigation.url) else { return }
            lastHandledRequestID = navigation.id
            var request = URLRequest(url: navigation.url)
            request.setValue("ios-app", forHTTPHeaderField: "X-Crush-Client")
            if Self.normalizeAuthPath(navigation.url.path) == "/onboarding/phone/" {
                request.cachePolicy = .reloadIgnoringLocalCacheData
            }
            #if CRUSH_STAGING
            if navigation.url.path.hasPrefix("/api/mobile/ios/auth/complete/") {
                request.cachePolicy = .reloadIgnoringLocalCacheData
                signInNavigation = webView.load(request)
                if signInNavigation == nil {
                    showSignInIssue("The app couldn't open the sign-in result.")
                }
                return
            }
            #endif
            webView.load(request)
        }

        func webView(_ webView: WKWebView, didCommit navigation: WKNavigation!) {
            // The new document has now replaced the page that registered the
            // watches, so its callbacks are gone: stop the native sensors. Not
            // earlier: a provisional load that fails (DNS, TLS, network) leaves
            // the old page and its live watch in place.
            locationBridge?.stopAll()
        }

        func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
            #if CRUSH_STAGING
            if navigation === signInNavigation { signInNavigation = nil }
            #endif
            NativeBridge.syncNotificationPermission(in: webView)
        }

        #if CRUSH_STAGING
        func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
            handleSignInFailure(navigation)
        }

        func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
            handleSignInFailure(navigation)
        }

        private func handleSignInFailure(_ navigation: WKNavigation?) {
            guard let navigation, navigation === signInNavigation else { return }
            signInNavigation = nil
            showSignInIssue("The app couldn't connect to staging to finish sign-in.")
        }

        private func showSignInIssue(_ message: String) {
            appState.signInIssue = AppState.SignInIssue(message: message) { [weak self] in
                self?.startNativeAuth(freshSession: true)
            }
        }
        #endif

        // MARK: - Apple Wallet (.pkpass) & Geolocation

        /// Callback from injected JS fetches or handlers.
        func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
            if message.name == pkpassMessageName {
                guard message.frameInfo.isMainFrame,
                      isTrustedNativeOrigin(message.frameInfo.securityOrigin) else { return }
                // Reported back either way, so let the next tap through immediately
                // rather than waiting out the deadline.
                passDownloadStartedAt = nil
                guard let body = message.body as? [String: Any] else { return }
                let error = body["error"] as? String
                let base64 = body["data"] as? String

                if let base64, !base64.isEmpty,
                   let data = Data(base64Encoded: base64) {
                    presentAddPassesVC(with: data)
                } else {
                    showAddPassFailure(message: error)
                }
            } else if message.name == locationMessageName {
                guard message.frameInfo.isMainFrame,
                      isTrustedNativeOrigin(message.frameInfo.securityOrigin) else { return }
                if let body = message.body as? [String: Any] {
                    locationBridge?.handleMessage(body)
                }
            }
        }

        /// Kick off an authenticated `.pkpass` download by evaluating a fetch
        /// inside the web view. The fetch shares the page's cookie jar, so the
        /// wallet endpoint's `@login_required` lets the request through.
        func presentAddPassController(for url: URL) {
            guard let webView else { return }
            // Coalesce repeated taps. Each call starts an independent
            // authenticated download, and a profile whose Apple identifiers do
            // not exist yet would have them generated by both requests; the
            // backend claims them atomically so the loser adopts the winner's
            // values, but there is still nothing to gain from two downloads and
            // two native sheets.
            //
            // Deliberately a DEADLINE, not a boolean. A flag cleared only by
            // the JS bridge callback sticks forever if the page navigates away
            // or the web view reloads mid-fetch, and a stuck guard silently
            // no-ops every later tap — which is precisely the "Add to Apple
            // Wallet does nothing" symptom this whole change exists to fix.
            // A deadline cannot get stuck: the worst case is one ignored tap.
            if let startedAt = passDownloadStartedAt,
               Date().timeIntervalSince(startedAt) < Self.passDownloadCoalesceWindow {
                return
            }
            passDownloadStartedAt = Date()
            pendingPassURL = url
            // Escape backslashes and single quotes so the URL is safe to drop
            // into a JS single-quoted string literal. These site URLs are plain
            // HTTP(S) with no such characters, but the guard is cheap.
            let escaped = url.absoluteString
                .replacingOccurrences(of: "\\", with: "\\\\")
                .replacingOccurrences(of: "'", with: "\\'")

            let script = """
            (function () {
              var url = '\(escaped)';
              fetch(url, { credentials: 'same-origin' })
                .then(function (resp) {
                  if (!resp.ok) { throw new Error('HTTP ' + resp.status); }
                  return resp.blob();
                })
                .then(function (blob) {
                  var reader = new FileReader();
                  reader.onload = function () {
                    // result is "data:application/vnd.apple.pkpass;base64,AAAA..."
                    var b64 = String(reader.result).split(',')[1] || '';
                    window.webkit.messageHandlers.\(pkpassMessageName).postMessage({ data: b64 });
                  };
                  reader.onerror = function () {
                    window.webkit.messageHandlers.\(pkpassMessageName).postMessage({ error: 'read failed' });
                  };
                  reader.readAsDataURL(blob);
                })
                .catch(function (err) {
                  window.webkit.messageHandlers.\(pkpassMessageName).postMessage({ error: String(err && err.message || err) });
                });
            })();
            """
            // The JS fetch posts back asynchronously via the message handler.
            webView.evaluateJavaScript(script, completionHandler: nil)
        }

        /// Parse the downloaded bytes and present the native Add-Pass sheet.
        /// Falls back to Safari if the pass can't be parsed (e.g. the server
        /// returned an error page instead of a real `.pkpass`).
        private func presentAddPassesVC(with data: Data) {
            DispatchQueue.main.async { [weak self] in
                guard let self else { return }
                guard PKAddPassesViewController.canAddPasses() else {
                    self.showAddPassFailure(message: "Wallet isn't available on this device.")
                    return
                }
                do {
                    let pass = try PKPass(data: data)
                    guard let presentingVC = self.topViewController() else { return }
                    // init(pass:) is failable — it returns nil if the pass
                    // data is structured but not presentable.
                    guard let controller = PKAddPassesViewController(pass: pass) else {
                        self.showAddPassFailure(message: "Couldn't read the pass.")
                        return
                    }
                    controller.delegate = self
                    presentingVC.present(controller, animated: true)
                } catch {
                    self.showAddPassFailure(message: "Couldn't read the pass: \(error.localizedDescription)")
                }
            }
        }

        // MARK: - PKAddPassesViewControllerDelegate

        // The protocol's optional completion callback. Tapping Add or Cancel
        // invokes this; the prior addPassViewController(_:didFinishWith:) name
        // was invented and never called, so the sheet never dismissed.
        func addPassesViewControllerDidFinish(_ controller: PKAddPassesViewController) {
            controller.dismiss(animated: true)
        }

        // MARK: - Add-pass UI helpers

        private func showAddPassFailure(message: String? = nil, fallbackURL: URL? = nil) {
            DispatchQueue.main.async { [weak self] in
                guard let self, let presentingVC = self.topViewController() else { return }
                let alert = UIAlertController(
                    title: "Couldn't Add Pass",
                    message: message ?? "Apple Wallet could not be reached. Try again from Safari.",
                    preferredStyle: .alert
                )
                if let url = fallbackURL ?? self.pendingPassURL {
                    alert.addAction(UIAlertAction(title: "Open in Safari", style: .default) { _ in
                        UIApplication.shared.open(url)
                    })
                }
                alert.addAction(UIAlertAction(title: "OK", style: .cancel))
                presentingVC.present(alert, animated: true)
            }
        }

        /// The `.pkpass` URL we asked the JS bridge to fetch, retained so the
        /// failure fallback can still hand it to Safari if parsing fails.
        private var pendingPassURL: URL?

        /// When the in-flight `.pkpass` fetch started, so a double-tap cannot
        /// start a second download. Nil once the bridge reports back; expires
        /// on its own so it can never wedge the button (see
        /// presentAddPassController).
        private var passDownloadStartedAt: Date?

        /// How long a started download suppresses further taps.
        private static let passDownloadCoalesceWindow: TimeInterval = 15

        /// Walk the presented-VC chain to find the topmost controller to
        /// present from. SwiftUI's hosting controller sits at the root.
        private func topViewController() -> UIViewController? {
            guard let scene = UIApplication.shared.connectedScenes
                .compactMap({ $0 as? UIWindowScene })
                .first(where: { $0.activationState == .foregroundActive }),
                let window = scene.windows.first(where: { $0.isKeyWindow }) ?? scene.windows.first,
                let root = window.rootViewController else {
                return nil
            }
            var top = root
            while let presented = top.presentedViewController { top = presented }
            return top
        }

        func webView(
            _ webView: WKWebView,
            decidePolicyFor navigationAction: WKNavigationAction,
            decisionHandler: @escaping (WKNavigationActionPolicy) -> Void
        ) {
            guard let url = navigationAction.request.url else {
                decisionHandler(.allow)
                return
            }

            #if CRUSH_STAGING
            // After a denial iOS won't prompt again. Only a tap on the
            // first-party settings page may open this app's notification pane.
            if url.absoluteString == "app-settings:" {
                decisionHandler(.cancel)
                guard navigationAction.navigationType == .linkActivated,
                      navigationAction.sourceFrame.isMainFrame,
                      isTrustedNativeOrigin(navigationAction.sourceFrame.securityOrigin),
                      let settings = URL(string: UIApplication.openNotificationSettingsURLString)
                else { return }
                UIApplication.shared.open(settings)
                return
            }
            #endif

            if url.scheme == NativeAuthSession.callbackScheme {
                // Staging receives callbacks only through the active auth sheet.
                #if !CRUSH_STAGING
                if let completeURL = NativeAuthSession.completionURL(from: url) {
                    appState.load(completeURL)
                }
                #endif
                decisionHandler(.cancel)
                return
            }

            // Apple Wallet download routes must NOT be handed to WKWebView — it
            // can't render or add a pass and silently swallows the download (the
            // cause of "Add to Apple Wallet button does nothing" in the native
            // shell). The dashboard links to /wallet/apple/pass/ and event
            // tickets to /wallet/apple/event-ticket/<id>/pass/ — neither has a
            // .pkpass extension, so match the known wallet paths instead.
            if isAppleWalletPassURL(url) {
                presentAddPassController(for: url)
                decisionHandler(.cancel)
                return
            }

            // Handle the signed-in form before the ordinary provider login
            // rule. Starting a new login here loses process=connect and next.
            if navigationAction.request.httpMethod == "POST",
               navigationAction.sourceFrame.isMainFrame,
               navigationAction.targetFrame?.isMainFrame == true,
               isTrustedNativeOrigin(navigationAction.sourceFrame.securityOrigin),
               let page = self.webView?.url,
               let link = LuxIDPhoneLink(page: page, action: url, baseURL: appState.baseURL) {
                decisionHandler(.cancel)
                connectPhone(link, in: webView)
                return
            }

            if shouldStartNativeAuth(for: url) {
                decisionHandler(.cancel)
                startNativeAuth()
                return
            }

            if isInternal(url) {
                decisionHandler(.allow)
                return
            }

            openExternal(url)
            decisionHandler(.cancel)
        }

        /// The only pages that belong in ASWebAuthenticationSession: the login
        /// entry points themselves.
        ///
        /// `crush_login_required` bounces to `crush_lu:login` (`/<lang>/login/`)
        /// and allauth's own `@login_required` bounces to `/accounts/login/`, so
        /// both are here. Everything else under `/accounts/` — password reset,
        /// email management, connected accounts, the confirm-email landing — is
        /// an ordinary signed-in page and must stay in the WKWebView, which is
        /// where the member's session lives. Matching the whole prefix pushed
        /// those into a browser holding a different session.
        private static let authEntryPaths: Set<String> = ["/login/", "/accounts/login/"]

        private func shouldStartNativeAuth(for url: URL) -> Bool {
            guard isInternal(url) else { return false }
            let path = Self.normalizeAuthPath(url.path)
            #if CRUSH_STAGING
            // The retry button on an expired code must use a fresh auth sheet.
            if path == "/api/mobile/ios/auth/handoff/" || path == "/coach-playground/sso/start/" {
                return true
            }
            #endif
            return Self.authEntryPaths.contains(path) || Self.isProviderLoginStart(path)
        }

        /// `/accounts/<provider>/login/` — the "Continue with LuxID/Google/…"
        /// button on the in-app signup page.
        ///
        /// These must open the auth browser too. Left in the WKWebView, the
        /// OAuth state is stashed in the WebView's session while the provider
        /// redirect leaves for Safari, so the callback lands where it cannot be
        /// matched: signed in inside a browser, still anonymous in the app.
        ///
        /// Excludes `.../login/callback/`, which carries one segment more and
        /// only ever arrives in the browser that started the flow.
        private static func isProviderLoginStart(_ path: String) -> Bool {
            let segments = path.split(separator: "/", omittingEmptySubsequences: true)
            guard segments.count >= 3,
                  segments[0] == "accounts",
                  segments[segments.count - 1] == "login"
            else { return false }
            // /accounts/<provider>/login/ for a dedicated provider, and
            // /accounts/oidc/<provider_id>/login/ for one mounted on allauth's
            // generic OIDC provider, which carries an extra segment. Requiring
            // the last segment to be "login" keeps .../login/callback/ out.
            return segments.count == 3 || (segments.count == 4 && segments[1] == "oidc")
        }

        /// Drop the i18n language prefix and guarantee a trailing slash.
        ///
        /// The trailing slash is not cosmetic: `URL.path` is documented to strip
        /// one, so a suffix test against "/login/" is not something to rely on.
        /// Normalising both sides removes the question.
        private static func normalizeAuthPath(_ rawPath: String) -> String {
            var path = rawPath
            for language in ["/en", "/de", "/fr"] {
                if path == language {
                    return "/"
                }
                if path.hasPrefix(language + "/") {
                    path = String(path.dropFirst(language.count))
                    break
                }
            }
            return path.hasSuffix("/") ? path : path + "/"
        }

        private func connectPhone(_ link: LuxIDPhoneLink, in webView: WKWebView) {
            guard nativeAuthSession == nil, !preparingPhoneLink else { return }
            preparingPhoneLink = true
            let script = """
            if (location.origin !== appOrigin || location.pathname !== phonePath) return null;
            const csrf = document.querySelector('form[action*="/accounts/luxid/login/"] input[name="csrfmiddlewaretoken"]');
            if (!csrf?.value) return null;
            const response = await fetch('/api/mobile/ios/luxid/phone/', {
                method: 'POST', credentials: 'same-origin', mode: 'same-origin', redirect: 'error',
                headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf.value, 'X-Crush-Client': 'ios-app'},
                body: JSON.stringify({language})
            });
            return response.ok ? (await response.json()).code : null;
            """
            let requestID = lastHandledRequestID
            webView.callAsyncJavaScript(
                script,
                arguments: ["appOrigin": appState.baseURL.absoluteString,
                            "phonePath": "/\(link.language)/onboarding/phone/", "language": link.language],
                in: nil, in: .defaultClient
            ) { [weak self, weak webView] result in
                guard let self else { return }
                self.preparingPhoneLink = false
                guard let page = webView?.url, AppState.isAppOrigin(page),
                      page.path == link.phoneURL.path, self.lastHandledRequestID == requestID else { return }
                guard case .success(let value) = result, let code = value as? String,
                      let browser = link.browserURL(code: code) else {
                    self.showPhoneLinkFailure()
                    return
                }
                self.nativeAuthSession = NativeAuthSession(baseURL: self.appState.baseURL) { [weak self] outcome in
                    guard let self else { return }
                    self.nativeAuthSession = nil
                    guard let page = self.webView?.url, AppState.isAppOrigin(page),
                          page.path == link.phoneURL.path, self.lastHandledRequestID == requestID else { return }
                    switch outcome {
                    case .phoneReturned:
                        self.appState.load(link.phoneURL)
                        // Load immediately after sheet dismissal. SwiftUI's
                        // later update sees the same ID and skips the replay.
                        self.load(self.appState.navigation)
                    case .phoneIncomplete:
                        self.showPhoneLinkFailure("LuxID didn’t confirm the connection. Try again or verify by SMS.")
                    case .closed:
                        break // Leave the original form and any unsent number in place.
                    default:
                        self.showPhoneLinkFailure()
                    }
                }
                self.nativeAuthSession?.linkPhone(at: browser)
            }
        }

        private func showPhoneLinkFailure(_ message: String = "Couldn’t open verification. Try again or confirm your number by SMS.") {
            let alert = UIAlertController(
                title: "LuxID", message: message,
                preferredStyle: .alert
            )
            alert.addAction(UIAlertAction(title: "OK", style: .default))
            topViewController()?.present(alert, animated: true)
        }

        private func startNativeAuth(freshSession: Bool = false) {
            guard nativeAuthSession == nil, !preparingPhoneLink else { return }
            nativeAuthSession = NativeAuthSession(baseURL: appState.baseURL) { [weak self] outcome in
                guard let self else { return }
                self.nativeAuthSession = nil
                switch outcome {
                case .phoneReturned, .phoneIncomplete:
                    break
                case .authenticated(let completeURL):
                    self.appState.load(completeURL)
                    #if CRUSH_STAGING
                    // Load the existing web view as soon as the sheet returns.
                    // updateUIView sees the same ID, so no second redemption.
                    self.load(self.appState.navigation)
                    #endif
                #if CRUSH_STAGING
                case .closed:
                    self.showSignInIssue("The browser closed before returning a sign-in result.")
                case .invalidReply:
                    self.showSignInIssue("The browser returned an unexpected sign-in link.")
                case .unavailable:
                    self.showSignInIssue("The browser couldn't complete sign-in.")
                #else
                default: break
                #endif
                }
            }
            nativeAuthSession?.start(freshSession: freshSession)
        }

        private func openExternal(_ url: URL) {
            #if CRUSH_STAGING
            // Do not hand production deep links to a co-installed App Store app.
            guard ["https", "mailto", "tel", "sms"].contains(url.scheme?.lowercased() ?? ""),
                  url.host?.lowercased() != "crush.lu",
                  url.host?.lowercased() != "www.crush.lu" else { return }
            #endif
            UIApplication.shared.open(url)
        }

        /// WebKit asks for a new web view whenever a navigation targets one —
        /// `target="_blank"` anchors and `window.open()`. We have no tab UI, and
        /// leaving this unimplemented means WebKit's default applies: the
        /// navigation is silently dropped and the tap does nothing. Load it in
        /// the existing view instead (there are 8 internal `target="_blank"`
        /// links across the crush.lu templates, including the dashboard's
        /// "Add to Apple Wallet" anchor).
        ///
        /// The `.pkpass` links never actually reach here: `decidePolicyFor` runs
        /// first for new-window actions too (with `targetFrame == nil`), and
        /// cancels them into the native Add-Pass flow. This method is the
        /// backstop that makes that independent of tab-opening behaviour.
        func webView(
            _ webView: WKWebView,
            createWebViewWith configuration: WKWebViewConfiguration,
            for navigationAction: WKNavigationAction,
            windowFeatures: WKWindowFeatures
        ) -> WKWebView? {
            guard let url = navigationAction.request.url else { return nil }
            if isInternal(url) {
                webView.load(navigationAction.request)
            } else {
                openExternal(url)
            }
            // Returning nil tells WebKit we handled it and no new view is needed.
            return nil
        }

        func webView(
            _ webView: WKWebView,
            requestMediaCapturePermissionFor origin: WKSecurityOrigin,
            initiatedByFrame frame: WKFrameInfo,
            type: WKMediaCaptureType,
            decisionHandler: @escaping (WKPermissionDecision) -> Void
        ) {
            // QR scanners use the camera; coach video calls also need audio.
            // Only our HTTPS pages may ask. iOS still shows the system alerts
            // on first use, using the camera and microphone purpose strings.
            guard isTrustedNativeOrigin(origin) else {
                decisionHandler(.deny)
                return
            }
            switch type {
            case .camera, .microphone, .cameraAndMicrophone:
                decisionHandler(.grant)
            @unknown default:
                decisionHandler(.deny)
            }
        }

        @available(iOS 15.0, *)
        func webView(
            _ webView: WKWebView,
            requestDeviceOrientationAndMotionPermissionFor origin: WKSecurityOrigin,
            initiatedByFrame frame: WKFrameInfo,
            decisionHandler: @escaping (WKPermissionDecision) -> Void
        ) {
            guard frame.isMainFrame, isTrustedNativeOrigin(origin) else {
                decisionHandler(.deny)
                return
            }
            decisionHandler(.grant)
        }

        /// WKSecurityOrigin reports port 0 when the origin is on its scheme's
        /// default port, so https://crush.lu arrives as 0, not 443. 443 is
        /// accepted as well, so a WebKit that reports the default port
        /// explicitly still passes. Keep the parentheses: `&&` binds tighter
        /// than `||`, and without them any HTTPS origin on port 0 would pass.
        private func isTrustedNativeOrigin(_ origin: WKSecurityOrigin) -> Bool {
            origin.`protocol`.lowercased() == "https"
                && (origin.port == 0 || origin.port == 443)
                && isInternalHost(origin.host)
        }

        private func isInternal(_ url: URL) -> Bool {
            #if CRUSH_STAGING
            return AppState.isAppOrigin(url)
            #else
            return isInternalHost(url.host)
            #endif
        }

        /// True for the two Crush.lu routes that serve a `.pkpass` download.
        /// Host-scoped so a third-party URL using the same path can't trigger
        /// the native Add-Pass flow. Mirrors the backend routes in urls_crush.py:
        ///   - wallet/apple/pass/                          (member pass)
        ///   - wallet/apple/event-ticket/<id>/pass/        (event ticket)
        private func isAppleWalletPassURL(_ url: URL) -> Bool {
            guard isInternal(url) else { return false }
            let path = url.path.hasSuffix("/") ? url.path : url.path + "/"
            if path == "/wallet/apple/pass/" { return true }
            if path.hasPrefix("/wallet/apple/event-ticket/"), path.hasSuffix("/pass/") {
                return true
            }
            return false
        }

        private func isInternalHost(_ host: String?) -> Bool {
            guard let host = host?.lowercased() else { return false }
            #if CRUSH_STAGING
            return host == AppState.baseURL.host
            #else
            return host == "crush.lu" || host == "www.crush.lu" || host == "test.crush.lu"
            #endif
        }
    }
}

// MARK: - Native Location Bridge (CoreLocation -> WKWebView navigator.geolocation)

final class NativeLocationBridge: NSObject, CLLocationManagerDelegate {
    private let locationManager = CLLocationManager()
    private weak var webView: WKWebView?
    private var activeWatchIDs = Set<Int>()
    private var pendingCurrentPositionIDs = Set<Int>()
    /// Each request's `maximumAge` from the page's geolocation options, in seconds.
    private var maximumAgeByID: [Int: TimeInterval] = [:]
    /// Used when a page passes no `maximumAge`; it is what Crush Cache asks for.
    private static let defaultMaximumAge: TimeInterval = 5
    /// Floor for an explicit small or zero `maximumAge`: a live fix is already a
    /// fraction of a second old by the time it reaches the delegate.
    private static let minimumMaximumAge: TimeInterval = 1
    /// Never hand the page a fix older than this, whatever it asks for.
    private static let maximumMaximumAge: TimeInterval = 30
    /// Each request's `timeout` from the page's options, in seconds. A request
    /// without one (the spec default is Infinity) never times out.
    private var timeoutByID: [Int: TimeInterval] = [:]
    private var timeoutWorkItems: [Int: DispatchWorkItem] = [:]
    /// True while the page has installed its compass hook.
    private var hasHeadingConsumer = false
    private var isUpdatingLocation = false
    /// The user declined the temporary precise-location prompt on this page.
    private var declinedFullAccuracy = false
    private var lastLocation: CLLocation?
    private var isRequestingFullAccuracy = false
    private var isAppActive = true

    init(webView: WKWebView) {
        self.webView = webView
        super.init()
        locationManager.delegate = self
        locationManager.desiredAccuracy = kCLLocationAccuracyBestForNavigation
        locationManager.distanceFilter = 1.0
        locationManager.activityType = .fitness
        if CLLocationManager.headingAvailable() {
            locationManager.headingFilter = 1.0
        }
    }

    func handleMessage(_ body: [String: Any]) {
        guard let action = body["action"] as? String else { return }
        if action == "headingConsumer" {
            hasHeadingConsumer = (body["enabled"] as? Bool) ?? false
            updateHeadingUpdates()
            return
        }
        guard let id = body["id"] as? Int else { return }

        switch action {
        case "getCurrentPosition":
            maximumAgeByID[id] = Self.maximumAge(from: body)
            timeoutByID[id] = Self.timeout(from: body)
            // While the sensors already run, a repeated startUpdatingLocation
            // produces no new delivery and distanceFilter holds back a still
            // device: answer from the live stream's last fix when it is fresh.
            if isUpdatingLocation, let last = lastLocation, isUsable(last), isFresh(last, for: id) {
                forgetRequest(id)
                dispatchLocation(last, to: id)
                return
            }
            pendingCurrentPositionIDs.insert(id)
            armTimeout(for: id)
            ensureAuthorizationAndStart()
        case "watchPosition":
            maximumAgeByID[id] = Self.maximumAge(from: body)
            timeoutByID[id] = Self.timeout(from: body)
            activeWatchIDs.insert(id)
            armTimeout(for: id)
            ensureAuthorizationAndStart()
            if let last = lastLocation, isUsable(last), isFresh(last, for: id),
               Date().timeIntervalSince(last.timestamp) < 3.0 {
                dispatchLocation(last, to: id)
                armTimeout(for: id)
            }
        case "clearWatch":
            activeWatchIDs.remove(id)
            pendingCurrentPositionIDs.remove(id)
            forgetRequest(id)
            if activeWatchIDs.isEmpty && pendingCurrentPositionIDs.isEmpty {
                stopLocationServices()
            }
        default:
            break
        }
    }

    func stopAll() {
        forgetAllRequests()
        // The next document installs its own compass hook if it has one, and
        // may ask for precise location again.
        hasHeadingConsumer = false
        declinedFullAccuracy = false
        lastLocation = nil
        stopLocationServices()
    }

    func pauseForInactiveApp() {
        isAppActive = false
        stopLocationServices()
    }

    func resumeForActiveApp() {
        isAppActive = true
        guard !activeWatchIDs.isEmpty || !pendingCurrentPositionIDs.isEmpty else { return }
        ensureAuthorizationAndStart()
    }

    private func ensureAuthorizationAndStart() {
        DispatchQueue.main.async { [weak self] in
            guard let self else { return }
            // A clearWatch or a new document can remove every request between
            // queueing this block and running it: then prompt for nothing.
            guard !self.activeWatchIDs.isEmpty || !self.pendingCurrentPositionIDs.isEmpty else { return }
            let status = self.locationManager.authorizationStatus
            switch status {
            case .notDetermined:
                self.locationManager.requestWhenInUseAuthorization()
            case .authorizedWhenInUse, .authorizedAlways:
                self.startWithAppropriateAccuracy()
            case .denied, .restricted:
                self.failActiveRequests(code: 1, message: "Location permission denied")
            @unknown default:
                self.locationManager.requestWhenInUseAuthorization()
            }
        }
    }

    // MARK: - CLLocationManagerDelegate

    func locationManagerDidChangeAuthorization(_ manager: CLLocationManager) {
        DispatchQueue.main.async { [weak self] in
            guard let self else { return }
            let status = manager.authorizationStatus
            switch status {
            case .authorizedWhenInUse, .authorizedAlways:
                if !self.activeWatchIDs.isEmpty || !self.pendingCurrentPositionIDs.isEmpty {
                    self.startWithAppropriateAccuracy()
                }
            case .denied, .restricted:
                self.failActiveRequests(code: 1, message: "Location permission denied")
            case .notDetermined:
                break
            @unknown default:
                break
            }
        }
    }

    func locationManager(_ manager: CLLocationManager, didUpdateLocations locations: [CLLocation]) {
        guard let location = locations.last else { return }
        guard isUsable(location) else { return }
        lastLocation = location

        // Answer each request only with a fix inside its own maximumAge. Core
        // Location's first delivery after a start can be a cached fix, and
        // Crush Cache unlocks a station from the first position it receives,
        // so a pending getCurrentPosition waits for a fresh fix instead.
        let answeredIDs = pendingCurrentPositionIDs.filter { isFresh(location, for: $0) }
        pendingCurrentPositionIDs.subtract(answeredIDs)
        for id in answeredIDs {
            forgetRequest(id)
            dispatchLocation(location, to: id)
        }

        for id in activeWatchIDs where isFresh(location, for: id) {
            dispatchLocation(location, to: id)
            // A watch's timeout covers each wait for a fix: start the next one.
            armTimeout(for: id)
        }

        if activeWatchIDs.isEmpty && pendingCurrentPositionIDs.isEmpty {
            stopLocationServices()
        }
    }

    func locationManager(_ manager: CLLocationManager, didFailWithError error: Error) {
        let clErr = error as? CLError
        // Transient: Core Location keeps trying, and a fix usually follows.
        if clErr?.code == .locationUnknown { return }
        if clErr?.code == .denied {
            failActiveRequests(code: 1, message: "Location permission denied")
        } else {
            dispatchError(code: 2, message: "Location unavailable: \(error.localizedDescription)", to: nil)
            // The page drops a one-shot request's callbacks on its error, so
            // end it here too. Watches stay and keep trying.
            for id in pendingCurrentPositionIDs {
                forgetRequest(id)
            }
            pendingCurrentPositionIDs.removeAll()
            if activeWatchIDs.isEmpty {
                stopLocationServices()
            }
        }
    }

    func locationManager(_ manager: CLLocationManager, didUpdateHeading newHeading: CLHeading) {
        let headingAge = Date().timeIntervalSince(newHeading.timestamp)
        guard newHeading.headingAccuracy.isFinite,
              newHeading.headingAccuracy >= 0,
              headingAge >= -5,
              headingAge <= 30 else { return }
        let heading = newHeading.trueHeading >= 0 ? newHeading.trueHeading : newHeading.magneticHeading
        guard heading >= 0 else { return }
        let js = "if (typeof window.__crushHeadingUpdate === 'function') { window.__crushHeadingUpdate(\(heading)); }"
        DispatchQueue.main.async { [weak self] in
            self?.webView?.evaluateJavaScript(js, completionHandler: nil)
        }
    }

    private func dispatchLocation(_ location: CLLocation, to id: Int) {
        let lat = location.coordinate.latitude
        let lng = location.coordinate.longitude
        let accuracy = location.horizontalAccuracy
        let altitude = location.altitude
        let altAcc = location.verticalAccuracy >= 0 ? "\(location.verticalAccuracy)" : "null"
        let heading = location.course >= 0 ? "\(location.course)" : "null"
        let speed = location.speed >= 0 ? "\(location.speed)" : "null"
        let timestamp = Int64(location.timestamp.timeIntervalSince1970 * 1000)

        let js = """
        if (typeof window.__crushLocationSuccess === 'function') {
            window.__crushLocationSuccess(\(id), {
                coords: {
                    latitude: \(lat),
                    longitude: \(lng),
                    accuracy: \(accuracy),
                    altitude: \(altitude),
                    altitudeAccuracy: \(altAcc),
                    heading: \(heading),
                    speed: \(speed)
                },
                timestamp: \(timestamp)
            });
        }
        """
        DispatchQueue.main.async { [weak self] in
            self?.webView?.evaluateJavaScript(js, completionHandler: nil)
        }
    }

    private func dispatchError(code: Int, message: String, to targetID: Int?) {
        let escaped = (try? JSONSerialization.data(withJSONObject: [message], options: [.fragmentsAllowed]))
            .flatMap { String(data: $0, encoding: .utf8) }
            .map { String($0.dropFirst().dropLast()) } ?? "\"Location unavailable\""
        let targets = targetID.map { Set([$0]) } ?? activeWatchIDs.union(pendingCurrentPositionIDs)
        for id in targets {
            let js = """
            if (typeof window.__crushLocationError === 'function') {
                window.__crushLocationError(\(id), {
                    code: \(code),
                    message: \(escaped),
                    PERMISSION_DENIED: 1,
                    POSITION_UNAVAILABLE: 2,
                    TIMEOUT: 3
                });
            }
            """
            DispatchQueue.main.async { [weak self] in
                self?.webView?.evaluateJavaScript(js, completionHandler: nil)
            }
        }
    }

    private func isUsable(_ location: CLLocation) -> Bool {
        let age = Date().timeIntervalSince(location.timestamp)
        return CLLocationCoordinate2DIsValid(location.coordinate)
            && location.horizontalAccuracy.isFinite
            && location.horizontalAccuracy > 0
            && age >= -5
            && age <= Self.maximumMaximumAge
    }

    private func isFresh(_ location: CLLocation, for id: Int) -> Bool {
        let maximumAge = maximumAgeByID[id] ?? Self.defaultMaximumAge
        return Date().timeIntervalSince(location.timestamp) <= maximumAge
    }

    /// The page's `maximumAge` (milliseconds) in seconds, clamped to
    /// [minimumMaximumAge, maximumMaximumAge]. JS Infinity maps to the cap.
    private static func maximumAge(from body: [String: Any]) -> TimeInterval {
        guard let options = body["options"] as? [String: Any],
              let milliseconds = (options["maximumAge"] as? NSNumber)?.doubleValue,
              !milliseconds.isNaN,
              milliseconds >= 0 else {
            return defaultMaximumAge
        }
        return min(max(milliseconds / 1000, minimumMaximumAge), maximumMaximumAge)
    }

    private func startWithAppropriateAccuracy() {
        if #available(iOS 14.0, *), locationManager.accuracyAuthorization == .reducedAccuracy {
            // Declined once: do not ask again on every watch restart. Turning
            // Precise Location on in Settings brings us back here through
            // locationManagerDidChangeAuthorization or resumeForActiveApp.
            guard !declinedFullAccuracy else {
                // A request made after the decline still gets its answer.
                reportPreciseLocationRequired()
                return
            }
            guard !isRequestingFullAccuracy else { return }
            isRequestingFullAccuracy = true
            locationManager.requestTemporaryFullAccuracyAuthorization(
                withPurposeKey: "CacheNavigation"
            ) { [weak self] _ in
                // The completion receives only an optional error, never the
                // granted level. iOS updates accuracyAuthorization before it
                // calls this, so read the user's answer back from the manager.
                DispatchQueue.main.async {
                    guard let self else { return }
                    self.isRequestingFullAccuracy = false
                    // The user can leave the hunt while the system prompt is
                    // visible. Do not restart sensors for a canceled watch.
                    guard !self.activeWatchIDs.isEmpty || !self.pendingCurrentPositionIDs.isEmpty else { return }
                    guard self.locationManager.accuracyAuthorization == .fullAccuracy else {
                        self.declinedFullAccuracy = true
                        self.reportPreciseLocationRequired()
                        return
                    }
                    self.startLocationServices()
                }
            }
            return
        }
        declinedFullAccuracy = false
        startLocationServices()
    }

    /// Tell the page precise location is required and end its one-shot
    /// requests, but keep its watches registered. The page stops recreating a
    /// denied watch, so dropping it would strand the hunt until a reload; kept,
    /// the watch receives the first fix once Precise Location is turned on,
    /// and the page's success handler clears its denied state.
    private func reportPreciseLocationRequired() {
        dispatchError(
            code: 1,
            message: "Precise location is required for Cache navigation. Enable Precise Location in Settings and try again.",
            to: nil
        )
        for id in pendingCurrentPositionIDs {
            forgetRequest(id)
        }
        pendingCurrentPositionIDs.removeAll()
    }

    private func startLocationServices() {
        guard isAppActive else { return }
        locationManager.startUpdatingLocation()
        isUpdatingLocation = true
        updateHeadingUpdates()
        // Timeouts measure acquisition time only: they start with the sensors.
        for id in activeWatchIDs.union(pendingCurrentPositionIDs) where timeoutWorkItems[id] == nil {
            armTimeout(for: id)
        }
    }

    /// The heading sensor runs only while the page shows a compass and the
    /// location sensors are running for it.
    private func updateHeadingUpdates() {
        guard CLLocationManager.headingAvailable() else { return }
        if hasHeadingConsumer && isAppActive && isUpdatingLocation {
            locationManager.startUpdatingHeading()
        } else {
            locationManager.stopUpdatingHeading()
        }
    }

    /// Report the failure and end one-shot requests, but keep watches
    /// registered: cache-play.js never recreates a denied watch, so a kept
    /// watch is what resumes the hunt once Location is enabled in Settings.
    private func failActiveRequests(code: Int, message: String) {
        dispatchError(code: code, message: message, to: nil)
        for id in pendingCurrentPositionIDs {
            forgetRequest(id)
        }
        pendingCurrentPositionIDs.removeAll()
        stopLocationServices()
    }

    private func stopLocationServices() {
        locationManager.stopUpdatingLocation()
        isUpdatingLocation = false
        locationManager.stopUpdatingHeading()
        // No acquisition while stopped (background, permission prompt, idle):
        // pause every timeout. The next start gives each request a full wait.
        timeoutWorkItems.values.forEach { $0.cancel() }
        timeoutWorkItems.removeAll()
    }

    /// Forget one request's freshness window and pending timeout.
    private func forgetRequest(_ id: Int) {
        maximumAgeByID.removeValue(forKey: id)
        timeoutByID.removeValue(forKey: id)
        timeoutWorkItems.removeValue(forKey: id)?.cancel()
    }

    /// Forget every request, when the page goes away or permission fails.
    private func forgetAllRequests() {
        activeWatchIDs.removeAll()
        pendingCurrentPositionIDs.removeAll()
        maximumAgeByID.removeAll()
        timeoutByID.removeAll()
        timeoutWorkItems.values.forEach { $0.cancel() }
        timeoutWorkItems.removeAll()
    }

    // MARK: - Request timeouts (W3C `timeout` option, error code 3)

    /// The page's `timeout` (milliseconds) in seconds, or nil for none.
    /// A non-finite value (JS Infinity, the spec default) means no timeout.
    private static func timeout(from body: [String: Any]) -> TimeInterval? {
        guard let options = body["options"] as? [String: Any],
              let milliseconds = (options["timeout"] as? NSNumber)?.doubleValue,
              milliseconds.isFinite else {
            return nil
        }
        return max(milliseconds, 0) / 1000
    }

    /// (Re)start the wait for this request's next fix. Only while the sensors
    /// run: startLocationServices arms requests that arrived before that.
    private func armTimeout(for id: Int) {
        timeoutWorkItems.removeValue(forKey: id)?.cancel()
        guard isUpdatingLocation, let timeout = timeoutByID[id] else { return }
        let item = DispatchWorkItem { [weak self] in
            self?.timeoutFired(for: id)
        }
        timeoutWorkItems[id] = item
        DispatchQueue.main.asyncAfter(deadline: .now() + timeout, execute: item)
    }

    private func timeoutFired(for id: Int) {
        timeoutWorkItems.removeValue(forKey: id)
        let isPending = pendingCurrentPositionIDs.contains(id)
        guard isPending || activeWatchIDs.contains(id) else { return }
        // Stopping the sensors cancels every timer; this only guards a timer
        // that had already been dequeued when they stopped.
        guard isUpdatingLocation else { return }
        dispatchError(code: 3, message: "Location request timed out", to: id)
        if isPending {
            // A one-shot request ends with its error.
            pendingCurrentPositionIDs.remove(id)
            forgetRequest(id)
            if activeWatchIDs.isEmpty && pendingCurrentPositionIDs.isEmpty {
                stopLocationServices()
            }
        }
        // A watch keeps looking; its next wait starts with its next fix or
        // sensor start. Re-arming here would loop on a zero or tiny timeout.
    }
}
