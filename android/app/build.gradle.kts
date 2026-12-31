plugins {
    id("com.android.application") version "9.1.1"
    id("org.jetbrains.kotlin.plugin.compose") version "2.3.21"
}
android {
    namespace = "app.ccr.mobile"
    compileSdk = 37
    defaultConfig {
        applicationId = "app.ccr.mobile"
        minSdk = 26
        targetSdk = 37
        versionCode = 15
        versionName = "0.9.4"
    }
    testOptions { unitTests.isIncludeAndroidResources = true }
    // Optional release signing: CI fills these from repository secrets.
    // Without LUNE_KEYSTORE_PATH the release build type stays unsigned.
    val keystore = System.getenv("LUNE_KEYSTORE_PATH")?.takeIf { it.isNotBlank() && file(it).exists() }
    signingConfigs {
        if (keystore != null) create("lune") {
            storeFile = file(keystore)
            storePassword = System.getenv("LUNE_KEYSTORE_PASSWORD")
            keyAlias = System.getenv("LUNE_KEY_ALIAS")
            keyPassword = System.getenv("LUNE_KEY_PASSWORD")
        }
    }
    buildTypes {
        getByName("release") {
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"))
            if (keystore != null) signingConfig = signingConfigs.getByName("lune")
        }
        create("preview") {
            initWith(getByName("release"))
            matchingFallbacks += "release"
            isDebuggable = false
            isMinifyEnabled = true
            isShrinkResources = true
            signingConfig = signingConfigs.getByName("debug")
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"))
        }
    }
    buildFeatures {
        compose = true
        buildConfig = true
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}
dependencies {
    implementation("org.jetbrains.kotlinx:kotlinx-serialization-json:1.11.0")
    implementation("androidx.activity:activity-compose:1.13.0")
    implementation("androidx.compose.animation:animation:1.12.1")
    implementation("androidx.compose.foundation:foundation:1.12.1")
    implementation("androidx.compose.material3:material3:1.5.0")
    implementation("androidx.lifecycle:lifecycle-runtime-compose:2.10.0")
    implementation("androidx.lifecycle:lifecycle-viewmodel-compose:2.10.0")
    implementation("androidx.navigationevent:navigationevent:1.0.2")
    implementation("com.composables:icons-lucide:1.1.0") {
        exclude(group = "org.jetbrains.compose.foundation")
    }
    implementation("com.squareup.okhttp3:okhttp:5.3.2")
    // Backdrop blur for the optional 液态玻璃 setting. 1.7.x is the line built for Kotlin 2.3 / Compose 1.12.
    implementation("dev.chrisbanes.haze:haze:1.7.3")
    testImplementation("junit:junit:4.13.2")
    testImplementation("org.robolectric:robolectric:4.16.1")
}

// DefaultLifecycleObserver lives in lifecycle-common since 2.4.
configurations.configureEach {
    exclude(group = "androidx.lifecycle", module = "lifecycle-common-java8")
}

tasks.withType<Test>().configureEach {
    // Each Robolectric display profile needs a fresh Android main looper for Compose.
    forkEvery = 1
    maxHeapSize = "3g"
    inputs.property("motionCapture", System.getenv("LUNE_CAPTURE_MOTION") ?: "")
    inputs.property("toolLoopbackPort", System.getenv("CCR_TOOL_LOOPBACK_PORT") ?: "")
    inputs.property("loopbackPort", System.getenv("CCR_LOOPBACK_PORT") ?: "")
    systemProperty("robolectric.dependency.repo.url", "https://repo.maven.apache.org/maven2")
    System.getProperties().stringPropertyNames().filter { it.startsWith("robolectric.") }.forEach {
        systemProperty(it, System.getProperty(it))
    }
}
