import AuthenticationServices
import UIKit
import WebKit

extension Notification.Name {
    static let didUpdateAPNSToken = Notification.Name("didUpdateAPNSToken")
    static let didReceiveNotificationURL = Notification.Name("didReceiveNotificationURL")
}

final class NativeAuthSession: NSObject, ASWebAuthenticationPresentationContextProviding {
    #if CRUSH_STAGING
    static let callbackScheme = "crushluiosstaging"
    #else
    static let callbackScheme = "crushlu"
    #endif
    private static let redirectURI = callbackScheme + "://auth"

    private let baseURL: URL
    enum Outcome {
        case authenticated(URL)
        case phoneReturned
        case phoneIncomplete
        case closed
        case invalidReply
        case unavailable
    }

    private var completion: ((Outcome) -> Void)?
    private var session: ASWebAuthenticationSession?

    init(baseURL: URL, completion: @escaping (Outcome) -> Void) {
        self.baseURL = baseURL
        self.completion = completion
    }

    private func finish(_ result: Outcome) {
        // A failed start and the system completion can race. Only complete once.
        DispatchQueue.main.async { [self] in
            let handler = completion
            completion = nil
            session = nil
            handler?(result)
        }
    }

    func start(freshSession: Bool = false) {
        let handoffURL = URL(string: "/api/mobile/ios/auth/handoff/", relativeTo: baseURL)!.absoluteURL
        var components = URLComponents(url: handoffURL, resolvingAgainstBaseURL: false)
        components?.queryItems = [URLQueryItem(name: "redirect_uri", value: Self.redirectURI)]

        guard let url = components?.url else {
            finish(.unavailable)
            return
        }
        present(url, freshSession: freshSession, linkingPhone: false)
    }

    func linkPhone(at url: URL) {
        // A different member may be signed into Safari. Start from the
        // web view's handoff and discard this browser session on dismissal.
        present(url, freshSession: true, linkingPhone: true)
    }

    private func present(_ url: URL, freshSession: Bool, linkingPhone: Bool) {
        let authSession = ASWebAuthenticationSession(url: url, callbackURLScheme: Self.callbackScheme) { [weak self] callbackURL, error in
            guard let self else { return }
            guard let callbackURL else {
                let cancelled = (error as? ASWebAuthenticationSessionError)?.code == .canceledLogin
                self.finish(cancelled ? .closed : .unavailable)
                return
            }
            if linkingPhone {
                switch LuxIDPhoneLink.result(callbackURL, scheme: Self.callbackScheme) {
                case .refresh: self.finish(.phoneReturned)
                case .incomplete: self.finish(.phoneIncomplete)
                case nil: self.finish(.invalidReply)
                }
                return
            }
            guard let url = Self.completionURL(from: callbackURL) else {
                self.finish(.invalidReply)
                return
            }
            self.finish(.authenticated(url))
        }
        authSession.presentationContextProvider = self
        authSession.prefersEphemeralWebBrowserSession = freshSession
        session = authSession
        if !authSession.start() { finish(.unavailable) }
    }

    static func completionURL(from callback: URL) -> URL? {
        SignInCallback.completionURL(from: callback, baseURL: AppState.baseURL, scheme: callbackScheme)
    }

    func presentationAnchor(for session: ASWebAuthenticationSession) -> ASPresentationAnchor {
        UIApplication.shared.connectedScenes
            .compactMap { $0 as? UIWindowScene }
            .flatMap(\.windows)
            .first { $0.isKeyWindow } ?? ASPresentationAnchor()
    }
}

enum NativeBridge {
    static let appVersion = Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "1.0.0"

    private static let deviceIdKey = "iosDeviceId"

    static func syncNotificationPermission(in webView: WKWebView) {
        guard let page = webView.url, AppState.isAppOrigin(page) else { return }
        #if CRUSH_STAGING
        if AppDelegate.notificationPermissionDenied {
            // Also covers cold starts after permission was revoked in Settings.
            if let id = UserDefaults.standard.string(forKey: deviceIdKey), !id.isEmpty {
                postDevice(["deviceId": id], in: webView)
            }
            return
        }
        #endif
        guard let token = AppDelegate.apnsDeviceToken,
              let bundleID = Bundle.main.bundleIdentifier else { return }
        var deviceId = UserDefaults.standard.string(forKey: deviceIdKey)
        if deviceId == nil {
            deviceId = UUID().uuidString
            UserDefaults.standard.set(deviceId, forKey: deviceIdKey)
        }

        #if DEBUG
        let apnsEnvironment = "sandbox"
        #else
        let apnsEnvironment = "production"
        #endif

        let payload: [String: Any] = [
            "deviceToken": token,
            "deviceId": deviceId ?? "",
            "environment": apnsEnvironment,
            "bundleId": bundleID,
            "appVersion": appVersion,
            "appBuild": Bundle.main.infoDictionary?["CFBundleVersion"] as? String ?? "1",
            "deviceName": UIDevice.current.name,
            "systemVersion": UIDevice.current.systemVersion
        ]

        postDevice(payload, in: webView)
    }

    private static func postDevice(_ payload: [String: Any], in webView: WKWebView) {
        // Navigation can commit between the native URL check and execution.
        // Check the live document too and use an isolated JS world so page
        // scripts cannot replace fetch or inspect the token arguments.
        let script = """
        if (window.location.origin !== appOrigin) return;
        if (!document.querySelector('meta[name="crush-ios-session"][content="authenticated"]')) return;
        const csrfToken = document.getElementById('csrf-token-input')?.value
            || document.querySelector('input[name="csrfmiddlewaretoken"]')?.value;
        if (!csrfToken) return;
        const path = payload.deviceToken ? '/api/mobile/ios/devices/register/'
            : '/api/mobile/ios/devices/unregister/';
        const response = await fetch(appOrigin + path, {
            method: 'POST',
            mode: 'same-origin',
            credentials: 'same-origin',
            redirect: 'error',
            headers: {
                'Content-Type': 'application/json',
                'X-Crush-Client': 'ios-app',
                'X-CSRFToken': csrfToken
            },
            body: JSON.stringify(payload)
        });
        return response.ok;
        """
        webView.callAsyncJavaScript(
            script,
            arguments: ["appOrigin": AppState.baseURL.absoluteString, "payload": payload],
            in: nil,
            in: .defaultClient
        ) { result in
            switch result {
            case .success(let value) where value as? Bool == false:
                print("iOS device registration rejected")
            case .failure:
                print("iOS device registration interrupted")
            default:
                break
            }
        }
    }
}
