package io.github.ivokolarov0.mangavibe

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.app.AlertDialog
import android.content.ActivityNotFoundException
import android.content.Intent
import android.content.pm.ApplicationInfo
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.DocumentsContract
import android.view.KeyEvent
import android.view.View
import android.view.WindowInsets
import android.view.WindowManager
import android.view.inputmethod.EditorInfo
import android.view.inputmethod.InputMethodManager
import android.webkit.CookieManager
import android.webkit.PermissionRequest
import android.webkit.RenderProcessGoneDetail
import android.webkit.URLUtil
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import kotlin.concurrent.thread
import kotlin.math.max

/**
 * The whole app: MangaVibe's web app in a WebView that fills the screen between the phone's status
 * and navigation bars. The reader logic stays in the web app; this adds what a browser can't do over
 * plain HTTP: no browser bars, the screen kept on while reading, and page turns with the volume keys.
 */
class MainActivity : Activity() {

    private lateinit var root: View
    private lateinit var web: WebView
    private lateinit var setup: View
    private lateinit var address: EditText
    private lateinit var setupError: TextView
    private lateinit var connect: Button
    private lateinit var setupCancel: Button
    private lateinit var error: View
    private lateinit var saved: View
    private lateinit var savedList: LinearLayout

    /** checking which saved server answers, before loading the page */
    private var checking = false
    private var pausedAt = 0L

    /** Read offline was tapped: the page comes from what the web app keeps on the phone, not the server */
    private var readingOffline = false
    /** …and that page is there */
    private var offlineShown = false

    /** the server's origin, e.g. "http://192.168.1.20:8090"; null until set up */
    @Volatile
    var server: String? = null
        private set
    /** where the WebView finds it: the server itself, or for plain http the relay on the phone (Relay.kt) */
    private var page: String? = null
    lateinit var appVersion: String
        private set

    private var readerOpen = false
    private var volumeKeys = false
    private var fileCallback: ValueCallback<Array<Uri>>? = null
    /** a page's camera request, waiting for the user to answer Android's permission dialog */
    private var cameraRequest: PermissionRequest? = null
    /** the address of the file being downloaded, while the user picks where it goes */
    private var downloadUrl: String? = null

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        downloadUrl = savedInstanceState?.getString(DOWNLOAD)
        setContentView(R.layout.activity_main)
        root = findViewById(R.id.root)
        web = findViewById(R.id.web)
        setup = findViewById(R.id.setup)
        address = findViewById(R.id.address)
        setupError = findViewById(R.id.setup_error)
        connect = findViewById(R.id.connect)
        setupCancel = findViewById(R.id.setup_cancel)
        error = findViewById(R.id.error)
        saved = findViewById(R.id.saved)
        savedList = findViewById(R.id.saved_list)
        appVersion = packageManager.getPackageInfo(packageName, 0).versionName ?: "dev"

        padForSystemBars()

        val isDebugBuild = applicationInfo.flags and ApplicationInfo.FLAG_DEBUGGABLE != 0
        if (isDebugBuild) {
            WebView.setWebContentsDebuggingEnabled(true)  // chrome://inspect
        }
        web.setBackgroundColor(getColor(R.color.bg))
        web.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            // the web app looks for this to know it runs in the app
            userAgentString = "$userAgentString MangaVibeAndroid/$appVersion"
        }
        web.addJavascriptInterface(Bridge(this), "MangaVibeAndroid")
        web.webViewClient = Client()
        web.webChromeClient = Chrome()
        web.setDownloadListener { url, _, disposition, type, _ -> askWhereToSave(url, disposition, type) }

        connect.setOnClickListener { tryConnect() }
        address.setOnEditorActionListener { _, action, _ ->
            if (action == EditorInfo.IME_ACTION_GO) tryConnect()
            action == EditorInfo.IME_ACTION_GO
        }
        setupCancel.setOnClickListener { setup.visibility = View.GONE }
        findViewById<Button>(R.id.retry).setOnClickListener { retry() }
        findViewById<Button>(R.id.offline).setOnClickListener { readOffline() }
        findViewById<Button>(R.id.change).setOnClickListener { showSetup(true) }

        Server.saved(this)?.let { showThrough(it) }
        if (!openLink(intent)) {
            val s = server
            if (s == null) showSetup(false) else reach(null)
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        openLink(intent)
    }

    override fun onResume() {
        super.onResume()
        web.onResume()
        // back after a while, maybe somewhere else (left home): if the server is gone, find another
        val s = server
        val url = web.url
        if (pausedAt > 0 && System.currentTimeMillis() - pausedAt > 60_000 && showsServer() && !checking && s != null) {
            thread {
                val there = Server.answers(s, 3000)
                runOnUiThread {
                    if (server == s) {
                        // a book being read offline stays open: it doesn't need the server
                        if (there) readingOffline = false else if (!readingOffline) reach(url)
                    }
                }
            }
        }
        // the page loads reading progress again: another device may have read on meanwhile (#430)
        if (pausedAt > 0 && showsServer()) {
            val away = System.currentTimeMillis() - pausedAt
            web.evaluateJavascript("window.MangaVibeApp && MangaVibeApp.resumed && MangaVibeApp.resumed($away)", null)
        }
        pausedAt = 0
    }

    override fun onPause() {
        web.onPause()
        pausedAt = System.currentTimeMillis()
        super.onPause()
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        outState.putString(DOWNLOAD, downloadUrl)  // Android may close the app behind its file picker
    }

    override fun onDestroy() {
        speech?.shutdown()
        web.destroy()
        super.onDestroy()
    }

    /* ---------------- server ---------------- */

    private fun load(url: String) {
        readingOffline = false
        offlineShown = false
        setup.visibility = View.GONE
        error.visibility = View.GONE
        web.loadUrl(moved(url, server, page) ?: url)
    }

    /**
     * Makes [origin] the server. A plain http one goes through the relay: the WebView trusts an address
     * on the phone itself, so books can be saved there without HTTPS.
     */
    private fun showThrough(origin: String) {
        server = origin
        val relay = if (canKeepBooks(origin)) null else Relay.to(origin)
        if (relay != null) {
            CookieManager.getInstance().setCookie(relay.origin, "${relay.cookie}; Path=/; HttpOnly; SameSite=Strict")
        }
        page = relay?.origin ?: origin
    }

    /** [url], a page of [from], at [to]; null if it isn't one of [from]'s */
    private fun moved(url: String?, from: String?, to: String?): String? {
        val u = Uri.parse(url ?: return null)
        if (from == null || Server.origin(u) != from) return null
        return to + (u.encodedPath ?: "") + (u.encodedQuery?.let { "?$it" } ?: "") +
            (u.encodedFragment?.let { "#$it" } ?: "")
    }

    /**
     * The books saved on this phone (the web app's Offline reading plugin): its service worker answers
     * instead of the server. "?offline" tells it not to try the server first, which was just done.
     */
    private fun readOffline() {
        val s = server ?: return
        // the page still in the WebView can be MangaVibe's too: marked, so it isn't taken for the new one
        web.evaluateJavascript("window.mangaVibeBefore = true", null)
        load("$s/?offline=${System.currentTimeMillis()}#/settings/downloads")  // always a new page
        readingOffline = true
        showStatus(getString(R.string.offline_title), getString(R.string.offline_text), false)
        waitForOffline(10)
    }

    /** whether [url] is the one Read offline opens (the web app takes "offline" off once it runs) */
    private fun isOfflineUrl(url: String?): Boolean {
        val uri = Uri.parse(url ?: return false)
        return uri.isHierarchical && uri.getQueryParameter("offline") != null
    }

    /**
     * Shows the page once it's MangaVibe's, looking twice a second. Asked of the page itself: the
     * WebView's callbacks say "error" and "finished" while the service worker's page is still loading.
     * Not there after [tries]: nothing is kept on this phone.
     */
    private fun waitForOffline(tries: Int) {
        root.postDelayed({
            // another page was opened meanwhile, or this one is there
            if (!readingOffline || offlineShown || isDestroyed) return@postDelayed
            if (tries == 0) {
                readingOffline = false
                web.stopLoading()
                showStatus(getString(R.string.error_title), getString(R.string.offline_none), true)
                return@postDelayed
            }
            // the next try doesn't wait for the answer: there's none when the page is replaced meanwhile
            web.evaluateJavascript("!window.mangaVibeBefore && !!window.MangaVibeApp") { there ->
                if (readingOffline && there == "true") {
                    offlineShown = true
                    error.visibility = View.GONE
                }
            }
            waitForOffline(tries - 1)
        }, 500)
    }

    /** Browsers only keep books for a page opened over HTTPS or from the phone itself (as the relay is) */
    private fun canKeepBooks(origin: String): Boolean {
        val uri = Uri.parse(origin)
        return uri.scheme == "https" || uri.host == "localhost" || uri.host?.matches(LOOPBACK) == true
    }

    private fun canReadOffline(): Boolean = page?.let { canKeepBooks(it) } == true

    /** whether the page in the WebView is the server's (the bridge only listens to that page) */
    fun showsServer(): Boolean = page != null && Server.origin(Uri.parse(web.url ?: "")) == page

    private fun useServer(origin: String) {
        showThrough(origin)
        Server.save(this, origin)
        web.clearHistory()
    }

    /**
     * "Open in app" from the browser: mangavibe://open with the page in the "url" extra (Chrome passes
     * S.url=... that way) or query parameter. Sets the server up on first use. Returns false if the
     * intent isn't such a link.
     */
    private fun openLink(intent: Intent?): Boolean {
        val data = intent?.data ?: return false
        if (intent.action != Intent.ACTION_VIEW || data.scheme != "mangavibe") return false
        val url = intent.getStringExtra("url") ?: data.getQueryParameter("url") ?: return false
        val origin = Server.origin(Uri.parse(url)) ?: return false
        val current = server
        if (current == null || current == origin) {
            useServer(origin)
            load(url)
        } else {
            AlertDialog.Builder(this)
                .setTitle(R.string.switch_title)
                .setMessage(getString(R.string.switch_text, origin, current))
                .setPositiveButton(R.string.switch_yes) { _, _ -> useServer(origin); load(url) }
                .setNegativeButton(R.string.switch_no) { _, _ -> if (web.url == null) load(current) }
                .setCancelable(false)
                .show()
        }
        return true
    }

    fun showSetup(cancelable: Boolean) {
        setup.visibility = View.VISIBLE
        error.visibility = View.GONE
        setupCancel.visibility = if (cancelable && server != null) View.VISIBLE else View.GONE
        setupError.visibility = View.GONE
        address.setText(server?.removePrefix("http://") ?: "")
        address.setSelection(address.text.length)
        connect.isEnabled = true
        connect.setText(R.string.setup_connect)
        fillSaved()
    }

    /** the saved servers as buttons: tap to connect, hold to forget */
    private fun fillSaved() {
        savedList.removeAllViews()
        val known = Server.known(this)
        saved.visibility = if (known.isEmpty()) View.GONE else View.VISIBLE
        val dp = resources.displayMetrics.density
        for (origin in known) {
            val label = origin.removePrefix("http://")
            val b = Button(this).apply {
                text = if (origin == server) getString(R.string.saved_current, label) else label
                isAllCaps = false
                textSize = 15f
                setTextColor(getColor(R.color.text))
                setBackgroundResource(R.drawable.button_secondary_bg)
                stateListAnimator = null
                setOnClickListener {
                    address.setText(label)
                    tryConnect()
                }
                setOnLongClickListener {
                    AlertDialog.Builder(this@MainActivity)
                        .setTitle(getString(R.string.forget_title, label))
                        .setPositiveButton(R.string.forget_yes) { _, _ -> Server.forget(this@MainActivity, origin); fillSaved() }
                        .setNegativeButton(R.string.setup_cancel, null)
                        .show()
                    true
                }
            }
            savedList.addView(b, LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, (48 * dp).toInt())
                .apply { topMargin = (8 * dp).toInt() })
        }
    }

    private fun tryConnect() {
        val origin = Server.normalize(address.text.toString())
        if (origin == null) {
            showSetupError(getString(R.string.setup_bad_address))
            return
        }
        connect.isEnabled = false
        connect.setText(R.string.setup_checking)
        setupError.visibility = View.GONE
        thread {
            val check = Server.check(origin)
            runOnUiThread {
                connect.isEnabled = true
                connect.setText(R.string.setup_connect)
                if (check != Server.Check.OK) {
                    val msg = if (check == Server.Check.UNTRUSTED) R.string.setup_untrusted else R.string.setup_no_answer
                    showSetupError(getString(msg, origin))
                    return@runOnUiThread
                }
                getSystemService(InputMethodManager::class.java)?.hideSoftInputFromWindow(address.windowToken, 0)
                useServer(origin)
                load(origin)
            }
        }
    }

    private fun showSetupError(text: String) {
        setupError.text = text
        setupError.visibility = View.VISIBLE
    }

    /** the "can't reach" panel, also used for "Connecting…" (then without Try again and Read offline) */
    private fun showStatus(title: String, text: String, canRetry: Boolean, offline: Boolean = false) {
        findViewById<View>(R.id.offline).visibility = if (offline) View.VISIBLE else View.GONE
        findViewById<TextView>(R.id.error_title).text = title
        findViewById<TextView>(R.id.error_text).text = text
        findViewById<View>(R.id.retry).visibility = if (canRetry) View.VISIBLE else View.GONE
        error.visibility = View.VISIBLE
        setReaderState(false, false)
    }

    private val showConnecting = Runnable {
        server?.let { showStatus(getString(R.string.connecting_title), getString(R.string.connecting_text, it), false) }
    }

    /**
     * Loads [url] (a page of the current server, or its start page) after a quick check that the
     * server answers. An address that can't be reached (the home network's, while away) would leave
     * the WebView on a blank page for minutes before it gives up, so the check comes first. If the
     * current server doesn't answer ([skipCurrent]: it just failed), the other saved ones are tried,
     * and the first that answers takes over, on the same page.
     */
    private fun reach(url: String?, skipCurrent: Boolean = false) {
        val current = server ?: return
        val currentPage = page
        if (checking|| setup.visibility == View.VISIBLE) return
        checking = true
        val candidates = (if (skipCurrent) emptyList() else listOf(current)) +
            Server.known(this).filter { it != current }
        if (skipCurrent) showConnecting.run() else root.postDelayed(showConnecting, 600)
        thread {
            // the current one first: on the home network it answers at once
            val found = candidates.firstOrNull { Server.answers(it, if (it == current) 3000 else 5000) }
            runOnUiThread {
                checking = false
                root.removeCallbacks(showConnecting)
                // the user may have picked a server themselves meanwhile
                if (server != current || setup.visibility == View.VISIBLE) return@runOnUiThread
                if (found == null) {
                    showStatus(getString(R.string.error_title), getString(R.string.error_text, current), true, canReadOffline())
                    return@runOnUiThread
                }
                if (found != current) {
                    useServer(found)
                    Toast.makeText(this, getString(R.string.switched_to, found.removePrefix("http://")), Toast.LENGTH_SHORT).show()
                }
                load(samePage(url, currentPage, found))
            }
        }
    }

    /**
     * The page didn't load from the current server: try the others. Not while reading offline: the
     * WebView can report the server's error even when the service worker gave the page (waitForOffline),
     * or only after that has given up.
     */
    private fun showError(url: String?) {
        if (!readingOffline && !isOfflineUrl(url)) reach(url, skipCurrent = true)
    }

    /** [url] (a page of [from]) at [to], or [to]'s start page (also for Read offline's: a server was found) */
    private fun samePage(url: String?, from: String?, to: String): String =
        if (isOfflineUrl(url)) to else moved(url, from, to) ?: to

    private fun retry() = reach(web.url)

    /* ---------------- reader: screen on, volume keys ---------------- */

    fun setReaderState(open: Boolean, volumeKeys: Boolean) {
        readerOpen = open
        this.volumeKeys = volumeKeys
        if (open) window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        else window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
    }

    /* ---------------- reader: read aloud (the WebView has no speech synthesis) ---------------- */

    private var speech: Speech? = null

    fun speak(id: Int, text: String, rate: Float) {
        val s = speech ?: Speech(
            this,
            onStart = { run, part ->
                web.evaluateJavascript("window.MangaVibeApp && MangaVibeApp.speaking && MangaVibeApp.speaking($run, $part)", null)
            },
            onDone = { run ->
                web.evaluateJavascript("window.MangaVibeApp && MangaVibeApp.spoke && MangaVibeApp.spoke($run)", null)
            },
        ).also { speech = it }
        s.speak(id, text, rate)
    }

    fun stopSpeaking() {
        speech?.stop()
    }

    override fun dispatchKeyEvent(event: KeyEvent): Boolean {
        val code = event.keyCode
        val volume = code == KeyEvent.KEYCODE_VOLUME_DOWN || code == KeyEvent.KEYCODE_VOLUME_UP
        if (volume && readerOpen && volumeKeys && setup.visibility != View.VISIBLE && error.visibility != View.VISIBLE) {
            // one page per press; the key-up is swallowed too, so the volume doesn't change
            if (event.action == KeyEvent.ACTION_DOWN && event.repeatCount == 0) {
                val dir = if (code == KeyEvent.KEYCODE_VOLUME_DOWN) "next" else "prev"
                web.evaluateJavascript("window.MangaVibeApp && MangaVibeApp.volumeKey('$dir')", null)
            }
            return true
        }
        return super.dispatchKeyEvent(event)
    }

    /* ---------------- downloads (a WebView saves no files by itself) ---------------- */

    /** A download link of the server's (a look, a backup, a translation): Android asks where it goes */
    private fun askWhereToSave(url: String, disposition: String?, type: String?) {
        if (page == null || Server.origin(Uri.parse(url)) != page) return
        val plainType = type?.substringBefore(';')?.trim().takeUnless { it.isNullOrEmpty() } ?: "application/octet-stream"
        val ask = Intent(Intent.ACTION_CREATE_DOCUMENT)
            .addCategory(Intent.CATEGORY_OPENABLE)
            .setType(plainType)
            .putExtra(Intent.EXTRA_TITLE, URLUtil.guessFileName(url, disposition, plainType))
        downloadUrl = url
        try {
            @Suppress("DEPRECATION")
            startActivityForResult(ask, SAVE_FILE)
        } catch (e: ActivityNotFoundException) {
            downloadUrl = null
            Toast.makeText(this, R.string.download_failed, Toast.LENGTH_LONG).show()
        }
    }

    /**
     * Gets [url] and writes it to [to]. Here and not with Android's DownloadManager: that is another app,
     * which the relay doesn't answer. With the WebView's cookies (the login, the relay's own).
     */
    private fun download(url: String, to: Uri) {
        val cookies = CookieManager.getInstance().getCookie(url)
        val agent = web.settings.userAgentString
        thread {
            val done = try {
                val c = URL(url).openConnection() as HttpURLConnection
                c.connectTimeout = 10_000
                c.readTimeout = 5 * 60_000
                c.instanceFollowRedirects = false  // the cookies are for this server only
                c.setRequestProperty("User-Agent", agent)
                if (cookies != null) c.setRequestProperty("Cookie", cookies)
                try {
                    if (c.responseCode != 200) throw IOException("HTTP ${c.responseCode}")
                    val out = contentResolver.openOutputStream(to) ?: throw IOException("Can't write there")
                    out.use { c.inputStream.copyTo(it) }
                } finally {
                    c.disconnect()
                }
                true
            } catch (e: Exception) {
                // no half a file left behind
                try { DocumentsContract.deleteDocument(contentResolver, to) } catch (e: Exception) { /* not every place can */ }
                false
            }
            runOnUiThread {
                Toast.makeText(this, if (done) R.string.download_done else R.string.download_failed, Toast.LENGTH_LONG).show()
            }
        }
    }

    /* ---------------- back button ---------------- */

    @Deprecated("Deprecated in Java")
    @Suppress("DEPRECATION")
    override fun onBackPressed() {
        when {
            setup.visibility == View.VISIBLE && server != null && web.url != null -> setup.visibility = View.GONE
            setup.visibility == View.VISIBLE || error.visibility == View.VISIBLE -> super.onBackPressed()
            // the page closes its own panels first (reader options, sheets, dialogs)
            else -> web.evaluateJavascript("!!(window.MangaVibeApp && MangaVibeApp.back())") { handled ->
                if (handled == "true") return@evaluateJavascript
                if (web.canGoBack()) web.goBack() else super.onBackPressed()
            }
        }
    }

    /* ---------------- system bars ---------------- */

    /**
     * The status and navigation bars stay visible. The window draws behind them (always so from
     * Android 15 on, so the same on every version), and the root is padded to keep the page between
     * the bars, out of the camera cutout and above the keyboard.
     */
    @Suppress("DEPRECATION")  // setDecorFitsSystemWindows is the default from Android 15 on; still needed on 11-14
    private fun padForSystemBars() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            window.setDecorFitsSystemWindows(false)
        } else {
            window.decorView.systemUiVisibility = (View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                or View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN or View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION)
        }
        root.setOnApplyWindowInsetsListener { v, insets ->
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                val i = insets.getInsets(WindowInsets.Type.systemBars()
                    or WindowInsets.Type.displayCutout() or WindowInsets.Type.ime())
                v.setPadding(i.left, i.top, i.right, i.bottom)
            } else {
                // systemWindowInsets: the bars and, with adjustResize, the keyboard
                val cut = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) insets.displayCutout else null
                v.setPadding(max(insets.systemWindowInsetLeft, cut?.safeInsetLeft ?: 0),
                    max(insets.systemWindowInsetTop, cut?.safeInsetTop ?: 0),
                    max(insets.systemWindowInsetRight, cut?.safeInsetRight ?: 0),
                    max(insets.systemWindowInsetBottom, cut?.safeInsetBottom ?: 0))
            }
            // the padding already keeps the page clear: the WebView mustn't see the bars too, or the
            // page adds its own env(safe-area-inset-*) space on top (an empty row above the nav bar)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) WindowInsets.CONSUMED
            else insets.consumeSystemWindowInsets().let {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) it.consumeDisplayCutout() else it
            }
        }
    }

    /* ---------------- WebView ---------------- */

    private inner class Client : WebViewClient() {
        /** the server's pages stay in the app; everything else (AniList, GitHub, ...) opens in the browser */
        override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
            val uri = request.url
            if (page != null && Server.origin(uri) == page) return false
            // a link with the server's own address, while the WebView goes through the relay
            if (moved(uri.toString(), server, page) != null) {
                load(uri.toString())
                return true
            }
            try {
                startActivity(Intent(Intent.ACTION_VIEW, uri).addCategory(Intent.CATEGORY_BROWSABLE))
            } catch (e: ActivityNotFoundException) {
                Toast.makeText(this@MainActivity, R.string.no_app_for_link, Toast.LENGTH_SHORT).show()
            }
            return true
        }

        override fun onPageStarted(view: WebView, url: String, favicon: Bitmap?) {
            setReaderState(false, false)  // a fresh page: the reader tells us again if it opens
        }

        override fun onReceivedError(view: WebView, request: WebResourceRequest, err: WebResourceError) {
            if (request.isForMainFrame) showError(request.url.toString())
        }

        override fun onReceivedHttpError(view: WebView, request: WebResourceRequest, response: WebResourceResponse) {
            // e.g. a reverse proxy's 502 while the server restarts after an update
            if (request.isForMainFrame && response.statusCode >= 500) showError(request.url.toString())
        }

        override fun onRenderProcessGone(view: WebView, detail: RenderProcessGoneDetail): Boolean {
            recreate()  // the page's process crashed or was killed for memory: start over
            return true
        }
    }

    private inner class Chrome : WebChromeClient() {
        /** <input type="file"> (e.g. uploading a cover) */
        override fun onShowFileChooser(view: WebView, callback: ValueCallback<Array<Uri>>,
                                       params: FileChooserParams): Boolean {
            fileCallback?.onReceiveValue(null)
            fileCallback = callback
            try {
                @Suppress("DEPRECATION")
                startActivityForResult(params.createIntent(), PICK_FILE)
            } catch (e: ActivityNotFoundException) {
                fileCallback = null
                callback.onReceiveValue(null)
            }
            return true
        }

        /**
         * getUserMedia: the WebView denies it unless the app grants it here. Only the camera, and only
         * to the user's own server; Android asks for the camera permission the first time.
         */
        override fun onPermissionRequest(request: PermissionRequest) {
            val camera = PermissionRequest.RESOURCE_VIDEO_CAPTURE
            if (camera !in request.resources || Server.origin(request.origin) != page) {
                request.deny()
                return
            }
            if (checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
                request.grant(arrayOf(camera))
                return
            }
            cameraRequest?.deny()
            cameraRequest = request
            requestPermissions(arrayOf(Manifest.permission.CAMERA), ASK_CAMERA)
        }

        override fun onPermissionRequestCanceled(request: PermissionRequest) {
            if (cameraRequest == request) cameraRequest = null
        }
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, results: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, results)
        if (requestCode != ASK_CAMERA) return
        val request = cameraRequest ?: return
        cameraRequest = null
        if (results.firstOrNull() == PackageManager.PERMISSION_GRANTED) {
            request.grant(arrayOf(PermissionRequest.RESOURCE_VIDEO_CAPTURE))
        } else {
            request.deny()
        }
    }

    @Deprecated("Deprecated in Java")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        @Suppress("DEPRECATION")
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode == PICK_FILE) {
            fileCallback?.onReceiveValue(WebChromeClient.FileChooserParams.parseResult(resultCode, data))
            fileCallback = null
        } else if (requestCode == SAVE_FILE) {
            val url = downloadUrl
            val to = data?.data
            downloadUrl = null
            if (resultCode != RESULT_OK || url == null || to == null) return
            // only a document, as the picker gives it: a file:// path could be one of this app's own files
            val place = to.toString()
            if (place.startsWith("content://") && !place.contains("..")) {
                download(url, to)
            } else {
                Toast.makeText(this, R.string.download_failed, Toast.LENGTH_LONG).show()
            }
        }
    }

    private companion object {
        const val PICK_FILE = 1
        const val ASK_CAMERA = 2
        const val SAVE_FILE = 3
        const val DOWNLOAD = "download"
        val LOOPBACK = Regex("127\\.\\d+\\.\\d+\\.\\d+")
    }
}
