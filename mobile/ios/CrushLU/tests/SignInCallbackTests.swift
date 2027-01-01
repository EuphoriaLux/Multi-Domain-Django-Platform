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
        checkPhoneLinks(site: site, scheme: scheme)
    }

    static func checkPhoneLinks(site: URL, scheme: String) {
        let code = String(repeating: "a", count: 41) + "-_"
        let start = "\(site)/accounts/luxid/login/?process=connect&next="
        for language in ["en", "de", "fr"] {
            let phone = URL(string: "\(site)/\(language)/onboarding/phone/")!
            let action = URL(string: start + "%2F\(language)%2Fonboarding%2Fphone%2F")!
            guard let link = LuxIDPhoneLink(page: phone, action: action, baseURL: site),
                  link.phoneURL == phone, link.language == language,
                  link.browserURL(code: code)?.absoluteString == "\(site)/api/mobile/ios/luxid/phone/\(language)/\(code)/"
            else { fatalError("Missing browser handoff for \(language)") }
            let short = String(code.dropLast())
            for badCode in ["", short, code + "a", "/" + short, "%" + short] {
                precondition(link.browserURL(code: badCode) == nil)
            }
        }
        let path = "/en/onboarding/phone/"
        let page = URL(string: site.absoluteString + path)!
        let action = URL(string: start + path)!
        for bad in [
            "\(site)/accounts/luxid/login/",
            "\(site)/accounts/luxid/login/?process=login&next=" + path,
            "\(site)/accounts/google/login/?process=connect&next=" + path,
            start + "/de/onboarding/phone/", start + "/en/dashboard/",
            start + "https://example.org" + path, start + path + "&process=login",
            start + path + "#fragment", start + path + "&next=" + path,
            "https://crush.lu/accounts/luxid/login/?process=connect&next=" + path,
            "https://user@test.crush.lu/accounts/luxid/login/?process=connect&next=" + path,
            "http://test.crush.lu/accounts/luxid/login/?process=connect&next=" + path
        ] {
            precondition(LuxIDPhoneLink(page: page, action: URL(string: bad)!, baseURL: site) == nil)
        }
        for origin in ["https://example.org", "http://test.crush.lu", "https://test.crush.lu:8888"] {
            precondition(LuxIDPhoneLink(page: URL(string: origin + path)!, action: action, baseURL: site) == nil)
        }
        precondition(LuxIDPhoneLink.result(URL(string: scheme + "://luxid-return")!, scheme: scheme) == .refresh)
        precondition(LuxIDPhoneLink.result(URL(string: scheme + "://luxid-incomplete")!, scheme: scheme) == .incomplete)
        for bad in ["crushlu://luxid-return", scheme + "://auth?code=abc", scheme + "://luxid-return?next=/"] {
            precondition(LuxIDPhoneLink.result(URL(string: bad)!, scheme: scheme) == nil)
        }
        print("Verified LuxID phone handoffs and isolated return signals.")
    }
}
