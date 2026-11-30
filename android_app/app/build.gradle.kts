plugins {
    id("com.android.application")
}

android {
    namespace = "com.kamerakopru.app"
    compileSdk {
        version = release(37) { minorApiLevel = 2 }
    }

    defaultConfig {
        applicationId = "com.kamerakopru.app"
        minSdk = 24
        targetSdk = 36
        versionCode = 100
        versionName = "1.0.0"
        // OpenCV (kâğıt bulma) yalnız 64 bit ARM için (S21, Tab S8+ ve günümüz telefonları)
        ndk { abiFilters += listOf("arm64-v8a") }
    }

    // OpenCV kütüphanesi APK içinde sıkıştırılsın (indirme boyutu ~yarıya iner)
    packaging {
        jniLibs { useLegacyPackaging = true }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            // Android hata ayıklama anahtarıyla imzalanır; kendi anahtarınızla imzalamak için burayı değiştirin.
            signingConfig = signingConfigs.getByName("debug")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}

dependencies {
    implementation("com.google.ar:core:1.57.0")
    implementation("com.squareup.okhttp3:okhttp:5.5.1")
    // Kâğıt bulma: telefonda OpenCV
    implementation("org.opencv:opencv:4.9.0")
}
