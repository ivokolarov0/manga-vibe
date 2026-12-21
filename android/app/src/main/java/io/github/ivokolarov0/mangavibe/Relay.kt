package io.github.ivokolarov0.mangavibe

import java.io.BufferedInputStream
import java.io.EOFException
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.ServerSocket
import java.net.Socket
import java.net.SocketTimeoutException
import java.security.MessageDigest
import java.security.SecureRandom
import java.util.concurrent.Executors

/**
 * Passes the WebView's requests on to a plain http server, from an address on the phone itself.
 *
 * A WebView, like any browser, only lets a page keep books for offline reading when it comes over
 * HTTPS or from the device itself. So for an http:// server the WebView opens [origin], e.g.
 * "http://127.83.14.201:28090", and this hands every request to the server and the answer back.
 *
 * - It listens on the phone only, passes on to [target] only, and answers only requests that carry
 *   [cookie]: other apps on the phone can reach the address too, but don't know it.
 * - The address is made from the server's, so it stays the same (what a page keeps belongs to its
 *   address) and two servers never share a login or saved books.
 * - The server sees its own address in Host, Origin and Referer, as if the WebView had asked it.
 */
class Relay private constructor(private val target: String, private val listener: ServerSocket) {

    /** where the WebView finds the server */
    val origin = address(target)

    /** what the WebView has to send along, as "name=value" */
    val cookie = COOKIE + "=" + ByteArray(24).also { SecureRandom().nextBytes(it) }.joinToString("") { "%02x".format(it) }

    private val targetHost: String
    private val targetPort: Int

    init {
        val place = target.removePrefix("http://")
        val port = place.substringAfterLast(':', "").toIntOrNull()  // null too for "[fd00::1]" without a port
        targetHost = (if (port == null) place else place.substringBeforeLast(':')).removeSurrounding("[", "]")
        targetPort = port ?: 80
        threads.execute(::listen)
    }

    private fun listen() {
        while (!listener.isClosed) {
            try {
                val client = listener.accept()
                threads.execute { serve(client) }
            } catch (e: IOException) {
                Thread.sleep(100)  // closed, or out of sockets for a moment
            }
        }
    }

    /** the lines before the body; a header can be there more than once (Set-Cookie) */
    private class Head(val first: String, val fields: List<Pair<String, String>>) {
        operator fun get(name: String): String? = fields.firstOrNull { it.first.equals(name, true) }?.second
        fun has(name: String, word: String) = this[name]?.contains(word, true) == true

        fun send(out: OutputStream) {
            val text = StringBuilder(first).append("\r\n")
            for ((name, value) in fields) text.append(name).append(": ").append(value).append("\r\n")
            out.write(text.append("\r\n").toString().toByteArray(Charsets.ISO_8859_1))
        }
    }

    /** a connection to the server, kept a moment for the next request */
    private inner class Upstream : AutoCloseable {
        private val socket = connect()
        val input = BufferedInputStream(socket.getInputStream(), BUFFER)
        val output: OutputStream = socket.getOutputStream()
        var usedAt = 0L

        /** The server closes an idle one after 5 s, and after a change of network it leads nowhere */
        fun fresh() = System.nanoTime() - usedAt < 3_000_000_000L

        override fun close() = socket.close()

        private fun connect(): Socket {
            var failed: IOException? = null
            for (ip in InetAddress.getAllByName(targetHost)) {
                val s = Socket()
                try {
                    s.connect(InetSocketAddress(ip, targetPort), CONNECT_MS)
                    s.tcpNoDelay = true
                    s.soTimeout = ANSWER_MS
                    return s
                } catch (e: IOException) {
                    s.close()
                    failed = e
                }
            }
            throw failed ?: IOException("No address for $targetHost")
        }
    }

    /** One connection of the WebView's: its requests, one after another */
    private fun serve(client: Socket) {
        var upstream: Upstream? = null
        try {
            client.use {
                client.tcpNoDelay = true
                client.soTimeout = IDLE_MS
                val input = BufferedInputStream(client.getInputStream(), BUFFER)
                val output = client.getOutputStream()
                while (true) {
                    val asked = readHead(input) ?: return
                    val words = asked.first.split(' ')
                    if (words.size != 3 || !words[1].startsWith("/")) return refuse(output, "400 Bad Request")
                    if (!mine(asked)) return refuse(output, "403 Forbidden")

                    val bodyless = asked["Content-Length"].let { it == null || it.trim() == "0" } && asked["Transfer-Encoding"] == null
                    // only what can be asked twice goes over a used connection: it may turn out closed
                    val repeatable = bodyless && (words[0] == "GET" || words[0] == "HEAD")
                    val request = forServer(asked)

                    var answer: Head? = null
                    upstream?.let { used ->
                        if (repeatable && used.fresh()) {
                            answer = try { ask(used, request, null) } catch (e: IOException) { null }
                        }
                        if (answer == null) {
                            used.close()
                            upstream = null
                        }
                    }
                    if (answer == null) {
                        try {
                            val new = Upstream().also { upstream = it }
                            answer = ask(new, request, if (bodyless) null else input)
                        } catch (e: SocketTimeoutException) {
                            return refuse(output, "504 Gateway Timeout")
                        } catch (e: IOException) {
                            // what a proxy says too when the server is off: the web app knows it
                            return refuse(output, "502 Bad Gateway")
                        }
                    }
                    if (!passBack(upstream!!, answer!!, words[0], output) || asked.has("Connection", "close")) return
                }
            }
        } catch (e: IOException) {
            // the page went away, or the server did in the middle of an answer: both ends are closed
        } finally {
            upstream?.close()
        }
    }

    /** from this app's WebView, and meant for this address (not a website's name that points to it) */
    private fun mine(asked: Head): Boolean =
        asked["Host"] == origin.removePrefix("http://") &&
            asked.fields.any { (name, value) -> name.equals("Cookie", true) && value.split(';').any { it.trim() == cookie } }

    private fun forServer(asked: Head) = Head(asked.first, asked.fields.mapNotNull { (name, value) ->
        when (name.lowercase()) {
            "host" -> name to target.removePrefix("http://")
            "origin" -> name to (if (value == origin) target else value)
            "referer" -> name to (if (value.startsWith("$origin/")) target + value.removePrefix(origin) else value)
            "cookie" -> value.split(';').map { it.trim() }.filter { !it.startsWith("$COOKIE=") }
                .takeIf { it.isNotEmpty() }?.let { name to it.joinToString("; ") }
            "connection", "keep-alive", "proxy-connection" -> null  // about the connection to the WebView
            else -> name to value
        }
    })

    private fun forPage(answer: Head, last: Boolean) = Head(
        "HTTP/1.1 " + answer.first.substringAfter(' '),
        answer.fields.mapNotNull { (name, value) ->
            when (name.lowercase()) {
                "location" -> name to (if (value == target || value.startsWith("$target/")) origin + value.removePrefix(target) else value)
                "set-cookie" -> name to value.split(';').filter { !it.trim().startsWith("domain=", true) }.joinToString(";")
                "connection", "keep-alive" -> null
                else -> name to value
            }
        } + (if (last) listOf("Connection" to "close") else emptyList()),
    )

    private fun ask(server: Upstream, request: Head, body: InputStream?): Head {
        request.send(server.output)
        if (body != null) copyBody(request, body, server.output)
        server.output.flush()
        while (true) {
            val answer = readHead(server.input) ?: throw EOFException()
            if (status(answer) !in 100..199) return answer  // e.g. 103 Early Hints: the real one follows
        }
    }

    /** Whether both connections can be used for another request */
    private fun passBack(server: Upstream, answer: Head, method: String, output: OutputStream): Boolean {
        val empty = method == "HEAD" || status(answer) == 204 || status(answer) == 304
        // neither a length nor chunks: the answer ends when the server closes the connection
        val untilClosed = !empty && answer["Content-Length"] == null && !answer.has("Transfer-Encoding", "chunked")
        val last = untilClosed || answer.has("Connection", "close") || answer.first.startsWith("HTTP/1.0")
        forPage(answer, last).send(output)
        if (untilClosed) copy(server.input, output, Long.MAX_VALUE) else if (!empty) copyBody(answer, server.input, output)
        output.flush()
        server.usedAt = System.nanoTime()
        return !last
    }

    private fun refuse(output: OutputStream, status: String) {
        Head("HTTP/1.1 $status", listOf("Content-Length" to "0", "Cache-Control" to "no-store", "Connection" to "close")).send(output)
        output.flush()
    }

    private fun status(answer: Head) = answer.first.split(' ').getOrNull(1)?.toIntOrNull() ?: throw IOException("Not HTTP")

    private fun readHead(input: InputStream): Head? {
        val first = readLine(input) ?: return null
        val fields = ArrayList<Pair<String, String>>()
        while (true) {
            val line = readLine(input) ?: throw EOFException()
            if (line.isEmpty()) return Head(first, fields)
            if (fields.size == 200) throw IOException("Too many headers")
            fields += line.substringBefore(':') to line.substringAfter(':', "").trim()
        }
    }

    /** null at the end of the stream */
    private fun readLine(input: InputStream): String? {
        val line = StringBuilder()
        while (true) {
            val c = input.read()
            if (c == -1) return if (line.isEmpty()) null else throw EOFException()
            if (c == '\n'.code) return line.removeSuffix("\r").toString()
            if (line.length == 64 * 1024) throw IOException("Line too long")
            line.append(c.toChar())
        }
    }

    /** the body as [head] describes it; chunks are passed on as they are */
    private fun copyBody(head: Head, input: InputStream, output: OutputStream) {
        if (!head.has("Transfer-Encoding", "chunked")) {
            val length = head["Content-Length"]?.trim()?.toLongOrNull() ?: throw IOException("No length")
            if (copy(input, output, length) < length) throw EOFException()
            return
        }
        fun line(): String = (readLine(input) ?: throw EOFException())
            .also { output.write("$it\r\n".toByteArray(Charsets.ISO_8859_1)) }
        while (true) {
            val size = line().substringBefore(';').trim().toLongOrNull(16) ?: throw IOException("Bad chunk")
            if (size == 0L) break
            if (copy(input, output, size) < size) throw EOFException()
            line()
        }
        while (line().isNotEmpty()) { /* headers after the last chunk */ }
    }

    /** At most [length] bytes, each part as soon as it's there; how many there were */
    private fun copy(input: InputStream, output: OutputStream, length: Long): Long {
        val buffer = ByteArray(BUFFER)
        var done = 0L
        while (done < length) {
            val n = input.read(buffer, 0, minOf(buffer.size.toLong(), length - done).toInt())
            if (n == -1) break
            output.write(buffer, 0, n)
            done += n
        }
        return done
    }

    companion object {
        /** Not one Android gives out by itself (32768 and up), so it's free the next time too */
        private const val PORT = 28090
        private const val COOKIE = "mangavibe-app"
        private const val BUFFER = 16 * 1024
        private const val CONNECT_MS = 10_000
        private const val ANSWER_MS = 10 * 60_000  // an import or a big scan can take minutes to answer
        private const val IDLE_MS = 5 * 60_000

        private val threads = Executors.newCachedThreadPool { Thread(it, "relay").apply { isDaemon = true } }
        private var current: Relay? = null

        /**
         * The relay to an "http://…" [target]: the running one, or a new one in place of the one to
         * another server. Null when it can't listen, e.g. another app has the address: then the
         * server is opened directly, without offline reading.
         */
        @Synchronized
        fun to(target: String): Relay? {
            current?.let {
                if (it.target == target && !it.listener.isClosed) return it
                it.listener.close()
            }
            current = try {
                val host = address(target).removePrefix("http://").substringBefore(':')
                Relay(target, ServerSocket(PORT, 50, InetAddress.getByName(host)))
            } catch (e: IOException) {
                null
            }
            return current
        }

        /** 127.x.y.z is all the phone itself. Changing how this is made loses what's saved. */
        fun address(target: String): String {
            val hash = MessageDigest.getInstance("SHA-256").digest(target.toByteArray())
            fun part(i: Int) = 1 + (hash[i].toInt() and 0xff) % 254
            return "http://127.${part(0)}.${part(1)}.${part(2)}:$PORT"
        }
    }
}
