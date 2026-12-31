// 模組分工見 DESIGN.md 第 7 節：core 不得依賴 engine-full，也不得依賴任何 GPL 套件。
plugins {
    id("com.android.application") version "9.5.3" apply false
    id("com.android.library") version "9.5.3" apply false
    id("org.jetbrains.kotlin.android") version "2.4.21" apply false
    id("org.jetbrains.kotlin.plugin.compose") version "2.4.21" apply false
}
