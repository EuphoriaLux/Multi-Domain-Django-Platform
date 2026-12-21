import UIKit
import UserNotifications

final class AppDelegate: NSObject, UIApplicationDelegate, UNUserNotificationCenterDelegate {
    // APNs may issue a new token after a restore. Only use a token delivered
    // by the system during the current launch, including after a later sign-in.
    private(set) static var apnsDeviceToken: String?

    func application(
        _ application: UIApplication,
        didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]? = nil
    ) -> Bool {
        UNUserNotificationCenter.current().delegate = self
        #if CRUSH_STAGING
        Self.refreshPushAuthorization()
        #else
        application.registerForRemoteNotifications()
        #endif
        return true
    }

    #if CRUSH_STAGING
    private(set) static var notificationPermissionDenied = false

    /// Also runs after the tester changes notification permission in Settings.
    static func refreshPushAuthorization() {
        UNUserNotificationCenter.current().getNotificationSettings { settings in
            DispatchQueue.main.async {
                notificationPermissionDenied = settings.authorizationStatus == .denied
                switch settings.authorizationStatus {
                case .authorized, .provisional, .ephemeral:
                    UIApplication.shared.registerForRemoteNotifications()
                default:
                    Self.apnsDeviceToken = nil
                    if notificationPermissionDenied {
                        NotificationCenter.default.post(name: .didUpdateAPNSToken, object: nil)
                    }
                }
            }
        }
    }

    // Make a test push visible even if the tester is still looking at the app.
    func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        willPresent notification: UNNotification,
        withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void
    ) {
        completionHandler([.banner, .list, .sound])
    }
    #endif

    static func requestPushAuthorization(completion: ((Bool) -> Void)? = nil) {
        UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .badge, .sound]) { granted, _ in
            DispatchQueue.main.async {
                if granted {
                    #if CRUSH_STAGING
                    Self.notificationPermissionDenied = false
                    #endif
                    UIApplication.shared.registerForRemoteNotifications()
                }
                completion?(granted)
            }
        }
    }

    func application(
        _ application: UIApplication,
        didRegisterForRemoteNotificationsWithDeviceToken deviceToken: Data
    ) {
        let token = deviceToken.map { String(format: "%02.2hhx", $0) }.joined()
        guard Self.apnsDeviceToken != token else { return }
        Self.apnsDeviceToken = token
        NotificationCenter.default.post(name: .didUpdateAPNSToken, object: token)
    }

    func application(
        _ application: UIApplication,
        didFailToRegisterForRemoteNotificationsWithError error: Error
    ) {
        print("Remote notification registration failed: \(error.localizedDescription)")
    }

    func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        didReceive response: UNNotificationResponse,
        withCompletionHandler completionHandler: @escaping () -> Void
    ) {
        let userInfo = response.notification.request.content.userInfo
        if let urlString = userInfo["url"] as? String, let url = URL(string: urlString) {
            NotificationCenter.default.post(name: .didReceiveNotificationURL, object: url)
        }
        completionHandler()
    }
}
