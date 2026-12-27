import SwiftUI
import UIKit
import Capacitor

public struct CapacitorView: UIViewControllerRepresentable {
    public func makeUIViewController(context: Context) -> CAPBridgeViewController {
        GustViewController()
    }

    public func updateUIViewController(_ vc: CAPBridgeViewController, context: Context) {}
}

enum GustThemeChrome {
    static let defaultsKey = "gust_theme_native"

    static var lightBackground: UIColor {
        UIColor(red: 236.0 / 255.0, green: 241.0 / 255.0, blue: 237.0 / 255.0, alpha: 1.0)
    }

    static var darkBackground: UIColor {
        UIColor(red: 18.0 / 255.0, green: 23.0 / 255.0, blue: 43.0 / 255.0, alpha: 1.0)
    }

    static func surfaceColor(for preference: String? = UserDefaults.standard.string(forKey: defaultsKey)) -> UIColor {
        switch preference {
        case "dark":
            return darkBackground
        case "light":
            return lightBackground
        default:
            return UIColor { traits in
                traits.userInterfaceStyle == .dark ? darkBackground : lightBackground
            }
        }
    }
}

final class GustViewController: CAPBridgeViewController {
    override func viewDidLoad() {
        super.viewDidLoad()
        applySurfaceChrome()
    }

    override func capacitorDidLoad() {
        applySurfaceChrome()
        bridge?.registerPluginInstance(GustPlugin())
    }

    func applySurfaceChrome(preference: String? = UserDefaults.standard.string(forKey: GustThemeChrome.defaultsKey)) {
        let color = GustThemeChrome.surfaceColor(for: preference)
        view.backgroundColor = color
        webView?.isOpaque = false
        webView?.backgroundColor = color
        webView?.scrollView.backgroundColor = color
    }
}
