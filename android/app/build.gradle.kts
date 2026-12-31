import java.util.Properties

plugins { id("com.android.application") }

// 簽章資料放在 repo 外或被忽略的 keystore.properties；沒有時用本機的偵錯金鑰
val signing = Properties().apply { rootProject.file("keystore.properties").takeIf { it.exists() }?.inputStream()?.use { load(it) } }

abstract class CopyRules : DefaultTask() {
    @get:InputFile abstract val rules: RegularFileProperty
    @get:OutputDirectory abstract val out: DirectoryProperty
    @TaskAction fun run() { rules.get().asFile.copyTo(out.get().file("rules.json").asFile, overwrite = true) }
}
// 網站規則與桌面版共用同一份檔案，不另外複製
val copyRules = tasks.register<CopyRules>("copyRules") { rules = rootProject.file("../ytbatch/sites/rules.json") }

android {
    namespace = "io.github.j7johnny.vidnom"
    compileSdk { version = release(37) { minorApiLevel = 1 } }
    defaultConfig {
        applicationId = "io.github.j7johnny.vidnom"
        minSdk = 29
        targetSdk = 36
        versionCode = 2
        versionName = "0.1.1"
        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"
    }
    signingConfigs {
        if (signing.isNotEmpty()) create("release") {
            storeFile = file(signing.getProperty("storeFile"))
            storePassword = signing.getProperty("storePassword")
            keyAlias = signing.getProperty("keyAlias")
            keyPassword = signing.getProperty("keyPassword")
        }
    }
    buildTypes {
        release {
            isMinifyEnabled = false
            signingConfig = signingConfigs.findByName("release") ?: signingConfigs.getByName("debug")
        }
    }
    splits { abi { isEnable = true; reset(); include("arm64-v8a", "x86_64"); isUniversalApk = false } }
    // Python 與 ffmpeg 以執行檔方式啟動，必須解壓到安裝目錄
    packaging { jniLibs { useLegacyPackaging = true } }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}

androidComponents {
    onVariants { it.sources.assets?.addGeneratedSourceDirectory(copyRules, CopyRules::out) }
}

dependencies {
    implementation(project(":core"))
    implementation(project(":engine-full"))
    androidTestImplementation("androidx.test:runner:1.7.0")
    androidTestImplementation("androidx.test.ext:junit:1.3.0")
}
