import Flutter
import UIKit
import UserNotifications

/// Starts the Flutter app and holds the native half of `lib/src/push.dart`. The
/// other half of `lib/src/guide.dart` is in `HuntSensors`.
@main
@objc class AppDelegate: FlutterAppDelegate, FlutterImplicitEngineDelegate {
  private var push: FlutterMethodChannel?
  private var hunt: HuntSensors?
  private var openedLink: String?
  private var appIsListening = false
  private var waitingForToken: [FlutterResult] = []

  override func application(
    _ application: UIApplication,
    didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]?
  ) -> Bool {
    // Before the start is over, or the tap that started the app gets lost.
    UNUserNotificationCenter.current().delegate = self
    return super.application(application, didFinishLaunchingWithOptions: launchOptions)
  }

  func didInitializeImplicitFlutterEngine(_ engineBridge: FlutterImplicitEngineBridge) {
    GeneratedPluginRegistrant.register(with: engineBridge.pluginRegistry)
    let channel = FlutterMethodChannel(
      name: "lu.crush.app/push",
      binaryMessenger: engineBridge.applicationRegistrar.messenger()
    )
    channel.setMethodCallHandler { [weak self] call, result in
      self?.answer(call, result)
    }
    push = channel
    hunt = HuntSensors(messenger: engineBridge.applicationRegistrar.messenger())
  }

  private func answer(_ call: FlutterMethodCall, _ result: @escaping FlutterResult) {
    switch call.method {
    case "openedLink":
      appIsListening = true
      result(openedLink)
      openedLink = nil
    case "permission":
      UNUserNotificationCenter.current().getNotificationSettings { settings in
        let answer: String
        switch settings.authorizationStatus {
        case .notDetermined: answer = "canAsk"
        case .denied: answer = "off"
        default: answer = "on"
        }
        DispatchQueue.main.async { result(answer) }
      }
    case "ask":
      UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .badge, .sound]) {
        allowed, _ in
        DispatchQueue.main.async { result(allowed ? "on" : "off") }
      }
    case "token":
      waitingForToken.append(result)
      UIApplication.shared.registerForRemoteNotifications()
    default:
      result(FlutterMethodNotImplemented)
    }
  }

  override func application(
    _ application: UIApplication,
    didRegisterForRemoteNotificationsWithDeviceToken deviceToken: Data
  ) {
    super.application(application, didRegisterForRemoteNotificationsWithDeviceToken: deviceToken)
    answerToken(deviceToken.map { String(format: "%02x", $0) }.joined())
  }

  override func application(
    _ application: UIApplication,
    didFailToRegisterForRemoteNotificationsWithError error: Error
  ) {
    super.application(application, didFailToRegisterForRemoteNotificationsWithError: error)
    answerToken(FlutterError(code: "no_token", message: error.localizedDescription, details: nil))
  }

  private func answerToken(_ answer: Any) {
    waitingForToken.forEach { $0(answer) }
    waitingForToken = []
  }

  /// Show messages also while the app is open.
  override func userNotificationCenter(
    _ center: UNUserNotificationCenter,
    willPresent notification: UNNotification,
    withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void
  ) {
    completionHandler([.banner, .list, .sound])
  }

  override func userNotificationCenter(
    _ center: UNUserNotificationCenter,
    didReceive response: UNNotificationResponse,
    withCompletionHandler completionHandler: @escaping () -> Void
  ) {
    if let link = response.notification.request.content.userInfo["url"] as? String {
      if appIsListening {
        push?.invokeMethod("opened", arguments: link)
      } else {
        openedLink = link
      }
    }
    completionHandler()
  }
}
