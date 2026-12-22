import Foundation

/// Exercise the app's parser with Foundation's URL handling on the macOS runner.
@main
enum SignInCallbackTests {
    static func main() {
        let site = URL(string: "https://test.crush.lu")!
        let scheme = "crushluiosstaging"
        let callback = "\(scheme)://auth"
        let code = "A_token-with_underScores-0123456789abcdefgh"

        func parse(_ raw: String) -> URL? {
            guard let url = URL(string: raw) else { fatalError("Invalid fixture: \(raw)") }
            return SignInCallback.completionURL(from: url, baseURL: site, scheme: scheme)
        }

        // Django encodes the redirect_uri once inside complete_url, then
        // encodes that whole URL again when building the 302 Location header.
        let django = "\(callback)?code=\(code)&complete_url=https%3A%2F%2Ftest.crush.lu"
            + "%2Fapi%2Fmobile%2Fios%2Fauth%2Fcomplete%2F\(code)%2F"
            + "%3Fredirect_uri%3Dcrushluiosstaging%253A%252F%252Fauth"
        let valid = [
            django,
            "\(callback)/?code=\(code)",
            "CrushLUIOSStaging://AuTh?code=\(code)",
            "\(callback)?code=\(code)&complete_url=https%3A%2F%2Fexample.org%2Fwrong",
        ]
        for raw in valid {
            guard let url = parse(raw),
                  let target = URLComponents(url: url, resolvingAgainstBaseURL: false),
                  target.scheme == site.scheme, target.host == site.host,
                  target.port == nil, target.user == nil, target.password == nil,
                  target.percentEncodedPath == "/api/mobile/ios/auth/complete/\(code)/",
                  target.queryItems == [URLQueryItem(name: "redirect_uri", value: callback)],
                  target.fragment == nil
            else { fatalError("Incorrect sign-in destination for \(raw)") }
        }

        let invalid = [
            "crushlu://auth?code=\(code)",
            "https://auth?code=\(code)",
            "\(scheme)://auth.example.org?code=\(code)",
            "\(scheme)://user@auth?code=\(code)",
            "\(scheme)://user:password@auth?code=\(code)",
            "\(callback):443?code=\(code)",
            "\(callback)/other?code=\(code)",
            "\(callback)?code=\(code)#fragment",
            "\(callback)?complete_url=https%3A%2F%2Fexample.org",
            "\(callback)?code=",
            "\(callback)?code=\(code)&code=\(code)",
            "\(callback)?code=\(code)&code=other",
            "\(callback)?code=\(code)%2Fmore",
            "\(callback)?code=\(code)%2B",
            "\(callback)?code=\(code)%20",
            "\(callback)?code=\(code)%C3%A9",
        ]
        for raw in invalid {
            guard parse(raw) == nil else { fatalError("Accepted invalid callback: \(raw)") }
        }
        print("Verified \(valid.count) valid and \(invalid.count) invalid sign-in callbacks.")
    }
}
