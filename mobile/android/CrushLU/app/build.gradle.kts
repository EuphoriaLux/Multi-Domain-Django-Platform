plugins {
    id("com.android.application")
    id("com.google.gms.google-services")
    id("com.google.firebase.crashlytics")
}

val uploadStoreFile = providers.gradleProperty("CRUSH_UPLOAD_STORE_FILE")
val env = providers.gradleProperty("CRUSH_ENV").getOrElse("production")
require(env in setOf("production", "staging", "local")) {
    "Unknown CRUSH_ENV '$env'"
}
val baseUrl = when (env) {
    "production" -> "https://crush.lu"
    "staging" -> "https://test.crush.lu"
    "local" -> "http://10.0.2.2:8000"
    else -> error("Unknown CRUSH_ENV '$env'")
}

val isStaging = (env == "staging")
val isLocal = (env == "local")
val appName = when {
    isStaging -> "Crush (Staging)"
    isLocal -> "Crush (Local)"
    else -> "Crush.lu"
}
val authScheme = when {
    isStaging -> "crushlustaging"
    isLocal -> "crushlulocal"
    else -> "crushlu"
}
val hostName = when {
    isStaging -> "test.crush.lu"
    isLocal -> "10.0.2.2"
    else -> "crush.lu"
}

// Fail configuration if the public Play identity could load the test site.
check(env != "production" || (baseUrl == "https://crush.lu" && hostName == "crush.lu")) {
    "Production Android releases must target crush.lu"
}

android {
    namespace = "lu.crush.app"
    compileSdk = 36

    if (isStaging) {
        // Override the shared adaptive icon and splash only in staging builds.
        sourceSets.getByName("debug").res.srcDir("src/staging/res")
        sourceSets.getByName("release").res.srcDir("src/staging/res")
    }

    buildFeatures {
        buildConfig = true
    }

    defaultConfig {
        applicationId = "lu.crush.app"
        // Non-production variants get their own application id so they can be
        // installed alongside (not over) the store-signed production app.
        if (isStaging) {
            applicationIdSuffix = ".staging"
        } else if (isLocal) {
            applicationIdSuffix = ".local"
        }
        minSdk = 26
        targetSdk = 36
        // CI (android-release.yml) passes -PCRUSH_VERSION_CODE=<seconds since
        // 2024-01-01>, a monotonic value computed at run time under a serialized
        // concurrency group so Play always sees increasing codes. The literal
        // fallback is only for local builds, which never upload.
        versionCode = providers.gradleProperty("CRUSH_VERSION_CODE").map { it.toInt() }.getOrElse(4)
        versionName = "1.0.6" + if (isStaging) "-staging" else ""
        buildConfigField("String", "BASE_URL", "\"$baseUrl\"")
        buildConfigField("String", "AUTH_SCHEME", "\"$authScheme\"")

        manifestPlaceholders["appName"] = appName
        manifestPlaceholders["appHost"] = hostName
        manifestPlaceholders["authScheme"] = authScheme
    }

    signingConfigs {
        create("release") {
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
            isMinifyEnabled = false
            if (uploadStoreFile.isPresent) {
                signingConfig = signingConfigs.getByName("release")
            }
        }
    }

}

dependencies {
    implementation("androidx.appcompat:appcompat:1.7.0")
    implementation("androidx.swiperefreshlayout:swiperefreshlayout:1.1.0")
    implementation("androidx.constraintlayout:constraintlayout:2.2.0")
    implementation("androidx.core:core-splashscreen:1.0.1")
    // Chrome Custom Tabs for the auth handoff. RFC 8252 appendix B.1 names the
    // in-app browser tab as the way to run a native-app authorization request;
    // targeting a concrete browser package is also what stops the handoff URL
    // resolving back into this app once its App Links are verified.
    implementation("androidx.browser:browser:1.8.0")
    implementation("com.google.android.material:material:1.12.0")

    // Firebase Cloud Messaging (FCM) + Crashlytics (crash reporting)
    implementation(platform("com.google.firebase:firebase-bom:33.10.0"))
    implementation("com.google.firebase:firebase-messaging")
    implementation("com.google.firebase:firebase-crashlytics")
}
