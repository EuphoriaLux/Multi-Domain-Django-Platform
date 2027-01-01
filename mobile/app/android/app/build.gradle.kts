plugins {
    id("com.android.application")
    id("com.google.gms.google-services")
    // The Flutter Gradle Plugin must be applied after the Android and Kotlin Gradle plugins.
    id("dev.flutter.flutter-gradle-plugin")
}

android {
    namespace = "lu.crush.app"
    compileSdk = 37
    ndkVersion = flutter.ndkVersion

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    defaultConfig {
        applicationId = "lu.crush.app"
        minSdk = 26
        targetSdk = flutter.targetSdkVersion
        versionCode = flutter.versionCode
        versionName = flutter.versionName
    }

    // Keep in step with CrushEnvironment in lib/src/config.dart. The private
    // builds have their own id, so they install next to the app from Play.
    flavorDimensions += "environment"
    productFlavors {
        create("production") {
            manifestPlaceholders["appName"] = "Crush.lu"
            manifestPlaceholders["appHost"] = "crush.lu"
            manifestPlaceholders["authScheme"] = "crushlu"
        }
        create("staging") {
            applicationIdSuffix = ".staging"
            versionNameSuffix = "-staging"
            manifestPlaceholders["appName"] = "Crush (Staging)"
            manifestPlaceholders["appHost"] = "test.crush.lu"
            manifestPlaceholders["authScheme"] = "crushlustaging"
        }
        create("local") {
            applicationIdSuffix = ".local"
            manifestPlaceholders["appName"] = "Crush (Local)"
            manifestPlaceholders["appHost"] = "10.0.2.2"
            manifestPlaceholders["authScheme"] = "crushlulocal"
        }
    }

    // Signed builds get the key on the command line, as in ../android/CrushLU.
    val uploadStoreFile = providers.gradleProperty("CRUSH_UPLOAD_STORE_FILE")
    signingConfigs {
        create("upload") {
            if (uploadStoreFile.isPresent) {
                storeFile = file(uploadStoreFile.get())
                storePassword = providers.gradleProperty("CRUSH_UPLOAD_STORE_PASSWORD").orNull
                keyAlias = providers.gradleProperty("CRUSH_UPLOAD_KEY_ALIAS").orNull
                keyPassword = providers.gradleProperty("CRUSH_UPLOAD_KEY_PASSWORD").orNull
            }
        }
    }

    buildTypes {
        release {
            // Without the key the release build stays unsigned: it compiles, but
            // nobody can install or upload it by mistake.
            if (uploadStoreFile.isPresent) {
                signingConfig = signingConfigs.getByName("upload")
            }
        }
    }
}

kotlin {
    compilerOptions {
        jvmTarget = org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17
    }
}

flutter {
    source = "../.."
}

dependencies {
    // Notifications. The rest of Firebase stays out.
    implementation(platform("com.google.firebase:firebase-bom:35.3.0"))
    implementation("com.google.firebase:firebase-messaging")

    // Signing in through the Facebook app. AndroidManifest.xml turns the rest off.
    implementation("com.facebook.android:facebook-login:19.1.0")
}
