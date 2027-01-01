import Foundation

/// Phone linking never signs the web view in. The system browser gets a
/// one-time handoff, then signals the app to read its own saved phone state.
struct LuxIDPhoneLink {
    let language: String
    let phoneURL: URL

    init?(page: URL, action: URL, baseURL: URL) {
        guard let target = URLComponents(url: action, resolvingAgainstBaseURL: false),
              target.percentEncodedPath == "/accounts/luxid/login/",
              target.fragment == nil,
              let query = target.queryItems, query.count == 2,
              query.contains(URLQueryItem(name: "process", value: "connect")),
              let language = ["en", "de", "fr"].first(where: {
                  query.contains(URLQueryItem(name: "next", value: "/\($0)/onboarding/phone/"))
              }),
              let phone = URL(string: "/\(language)/onboarding/phone/", relativeTo: baseURL)?.absoluteURL,
              page.path == phone.path,
              [page, action].allSatisfy({
                  $0.scheme == "https" && $0.host?.lowercased() == baseURL.host
                      && $0.user == nil && $0.password == nil && ($0.port == nil || $0.port == 443)
              })
        else { return nil }
        self.language = language
        self.phoneURL = phone
    }

    func browserURL(code: String) -> URL? {
        guard code.utf8.count == 43,
              code.allSatisfy({ $0.isASCII && ($0.isLetter || $0.isNumber || $0 == "-" || $0 == "_") })
        else { return nil }
        return URL(string: "/api/mobile/ios/luxid/phone/\(language)/\(code)/", relativeTo: phoneURL)?.absoluteURL
    }

    enum Return {
        case refresh, incomplete
    }

    static func result(_ callback: URL, scheme: String) -> Return? {
        switch callback.absoluteString {
        case scheme + "://luxid-return": return .refresh
        case scheme + "://luxid-incomplete": return .incomplete
        default: return nil
        }
    }
}

/// Interpret the reply from an active browser session. Only the one-time
/// code crosses the boundary. The app supplies the site and callback scheme.
enum SignInCallback {
    static func completionURL(from callback: URL, baseURL: URL, scheme: String) -> URL? {
        guard let reply = URLComponents(url: callback, resolvingAgainstBaseURL: false),
              reply.scheme?.lowercased() == scheme, reply.host?.lowercased() == "auth",
              reply.user == nil, reply.password == nil, reply.port == nil,
              reply.fragment == nil,
              reply.percentEncodedPath.isEmpty || reply.percentEncodedPath == "/",
              let codes = reply.queryItems?.filter({ $0.name == "code" }),
              codes.count == 1, let code = codes[0].value, !code.isEmpty,
              code.allSatisfy({ $0.isASCII && ($0.isLetter || $0.isNumber || $0 == "-" || $0 == "_") }),
              var target = URLComponents(url: baseURL, resolvingAgainstBaseURL: false)
        else { return nil }
        target.path = "/api/mobile/ios/auth/complete/\(code)/"
        target.queryItems = [URLQueryItem(name: "redirect_uri", value: scheme + "://auth")]
        return target.url
    }
}
