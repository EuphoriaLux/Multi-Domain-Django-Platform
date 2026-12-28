import AVFoundation
import CoreLocation
import Flutter
import UIKit

/// The native half of `lib/src/guide.dart`: where the phone points, a screen
/// that stays on meanwhile, and the sound when a team has arrived.
final class HuntSensors: NSObject, FlutterStreamHandler, CLLocationManagerDelegate {
  private let location = CLLocationManager()
  private var headings: FlutterEventSink?
  private var player: AVAudioPlayer?

  init(messenger: FlutterBinaryMessenger) {
    super.init()
    location.delegate = self
    location.headingFilter = 1
    FlutterEventChannel(name: "lu.crush.app/heading", binaryMessenger: messenger)
      .setStreamHandler(self)
    FlutterMethodChannel(name: "lu.crush.app/hunt", binaryMessenger: messenger)
      .setMethodCallHandler { [weak self] call, result in
        guard call.method == "arrived", let asset = call.arguments as? String else {
          return result(FlutterMethodNotImplemented)
        }
        self?.play(asset)
        result(nil)
      }
  }

  func onListen(
    withArguments arguments: Any?, eventSink events: @escaping FlutterEventSink
  ) -> FlutterError? {
    headings = events
    UIApplication.shared.isIdleTimerDisabled = true
    location.startUpdatingHeading()
    return nil
  }

  func onCancel(withArguments arguments: Any?) -> FlutterError? {
    headings = nil
    UIApplication.shared.isIdleTimerDisabled = false
    location.stopUpdatingHeading()
    return nil
  }

  func locationManager(_ manager: CLLocationManager, didUpdateHeading heading: CLHeading) {
    // Below 0: disturbed by something magnetic.
    guard heading.headingAccuracy >= 0 else { return }
    headings?(heading.trueHeading >= 0 ? heading.trueHeading : heading.magneticHeading)
  }

  private func play(_ asset: String) {
    let key = FlutterDartProject.lookupKey(forAsset: asset)
    guard let url = Bundle.main.url(forResource: key, withExtension: nil) else { return }
    // Next to the member's own music, and silent when the phone is.
    try? AVAudioSession.sharedInstance().setCategory(.ambient)
    player = try? AVAudioPlayer(contentsOf: url)
    player?.play()
  }
}
