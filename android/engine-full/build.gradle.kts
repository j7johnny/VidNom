// GitHub 完整版專用。youtubedl-android 與它附的 ffmpeg 是 GPL-3.0，只有 :app 可以引用這個模組。
plugins { id("com.android.library") }

android {
    namespace = "io.github.j7johnny.vidnom.full"
    compileSdk { version = release(37) { minorApiLevel = 1 } }
    defaultConfig { minSdk = 29 }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}

dependencies {
    implementation(project(":core"))
    implementation("io.github.junkfood02.youtubedl-android:library:0.18.1")
    implementation("io.github.junkfood02.youtubedl-android:ffmpeg:0.18.1")
}
