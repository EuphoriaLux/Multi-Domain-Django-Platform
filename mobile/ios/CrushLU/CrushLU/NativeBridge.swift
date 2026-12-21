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
    private let completion: (URL?) -> Void
    private var session: ASWebAuthenticationSession?

    init(baseURL: URL, completion: @escaping (URL?) -> Void) {
        self.baseURL = baseURL
        self.completion = completion
    }

    func start() {
        let handoffURL = URL(string: "/api/mobile/ios/auth/handoff/", relativeTo: baseURL)!.absoluteURL
        var components = URLComponents(url: handoffURL, resolvingAgainstBaseURL: false)
        components?.queryItems = [URLQueryItem(name: "redirect_uri", value: Self.redirectURI)]

        guard let url = components?.url else {
            completion(nil)
            return
        }

        let authSession = ASWebAuthenticationSession(url: url, callbackURLScheme: Self.callbackScheme) { [weak self] callbackURL, _ in
            self?.completion(callbackURL.flatMap { Self.completionURL(from: $0) })
        }
        authSession.presentationContextProvider = self
        authSession.prefersEphemeralWebBrowserSession = false
        session = authSession
        if !authSession.start() { completion(nil) }
    }

    static func completionURL(from callback: URL) -> URL? {
        // The handoff sends both a one-time code and a complete_url. Construct
        // the redemption URL here so a callback can never choose another host.
        guard let components = URLComponents(url: callback, resolvingAgainstBaseURL: false),
              components.scheme == callbackScheme, components.host == "auth",
              components.user == nil, components.password == nil, components.port == nil,
              components.path.isEmpty,
              let code = components.queryItems?.first(where: { $0.name == "code" })?.value,
              !code.isEmpty, code.allSatisfy({ $0.isASCII && ($0.isLetter || $0.isNumber || $0 == "-" || $0 == "_") })
        else { return nil }
        var target = URLComponents(url: AppState.baseURL, resolvingAgainstBaseURL: false)
        target?.path = "/api/mobile/ios/auth/complete/\(code)/"
        target?.queryItems = [URLQueryItem(name: "redirect_uri", value: redirectURI)]
        return target?.url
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
