package com.shema.app

import android.app.Application

/** Reads the colour choice and the language before any screen is built (the screens' palettes are read when an
 *  activity is constructed, which is before its onCreate). */
class App : Application() {
    override fun onCreate() {
        super.onCreate()
        Pal.init(this)
        Lang.init(this)
    }
}
