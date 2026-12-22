import Foundation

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
