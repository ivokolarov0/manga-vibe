package io.github.ivokolarov0.mangavibe

import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.util.concurrent.CopyOnWriteArrayList
import kotlin.concurrent.thread
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** The relay between plain sockets: a server that answers what the test tells it, and a client. */
class RelayTest {

    private val server = ServerSocket(0, 50, InetAddress.getByName("127.0.0.1"))
    private val target = "http://127.0.0.1:${server.localPort}"
    private val requests = CopyOnWriteArrayList<String>()
    @Volatile private var connections = 0
    /** for each request: the answer, and whether the server then closes the connection */
    @Volatile private var answer: (String) -> Pair<String, Boolean> = { ok("hello") to false }

    private val relay = Relay.to(target)!!
    private val host = relay.origin.removePrefix("http://")

    init {
        thread(isDaemon = true) {
            while (!server.isClosed) {
                val s = try { server.accept() } catch (e: Exception) { break }
                connections++
                thread(isDaemon = true) {
                    s.use {
                        while (true) {
                            val request = read(s) ?: break
                            requests += request
                            val (text, close) = answer(request)
                            s.getOutputStream().write(text.toByteArray(Charsets.ISO_8859_1))
                            if (close) break
                        }
                    }
                }
            }
        }
    }

    @After
    fun stop() = server.close()

    private fun ok(body: String, vararg headers: String) =
        "HTTP/1.1 200 OK\r\n" + headers.joinToString("") { "$it\r\n" } + "Content-Length: ${body.length}\r\n\r\n$body"

    /** one message with its body, as text; null when the other side closed */
    private fun read(s: Socket): String? {
        val input = s.getInputStream()
        val text = StringBuilder()
        fun more(): Boolean = input.read().let { if (it == -1) false else { text.append(it.toChar()); true } }
        while (!text.endsWith("\r\n\r\n")) if (!more()) return text.toString().ifEmpty { null }
        val length = Regex("(?i)content-length: (\\d+)").find(text)?.groupValues?.get(1)?.toInt()
        if (length != null) repeat(length) { more() }
        else if (text.contains("chunked")) while (!text.endsWith("0\r\n\r\n")) if (!more()) break
        return text.toString()
    }

    private fun connect() = Socket(host.substringBefore(':'), host.substringAfter(':').toInt()).apply { soTimeout = 10_000 }

    private fun request(first: String, vararg headers: String, body: String = "", cookie: String = relay.cookie, to: String = host) =
        "$first HTTP/1.1\r\nHost: $to\r\nCookie: a=1; $cookie; b=2\r\n" + headers.joinToString("") { "$it\r\n" } + "\r\n$body"

    private fun Socket.ask(text: String): String? {
        getOutputStream().write(text.toByteArray(Charsets.ISO_8859_1))
        return read(this)
    }

    private fun once(text: String): String? = connect().use { it.ask(text) }

    @Test
    fun theServerSeesItsOwnAddress() {
        val got = once(request("GET /x?y=1", "Origin: ${relay.origin}", "Referer: ${relay.origin}/a"))
        assertTrue(got!!.endsWith("hello"))
        val seen = requests.single()
        assertTrue(seen, seen.startsWith("GET /x?y=1 HTTP/1.1\r\n"))
        assertTrue(seen, seen.contains("Host: ${target.removePrefix("http://")}\r\n"))
        assertTrue(seen, seen.contains("Origin: $target\r\n"))
        assertTrue(seen, seen.contains("Referer: $target/a\r\n"))
        assertTrue(seen, seen.contains("Cookie: a=1; b=2\r\n"))  // not the relay's own
        assertFalse(seen, seen.contains(host))
    }

    @Test
    fun anotherWebsitesOriginStays() {
        once(request("POST /x", "Origin: http://evil.example", "Content-Length: 0"))
        assertTrue(requests.single().contains("Origin: http://evil.example\r\n"))
    }

    @Test
    fun onlyThisAppsWebViewIsAnswered() {
        assertTrue(once(request("GET /", cookie = "mangavibe-app=guess"))!!.startsWith("HTTP/1.1 403"))
        assertTrue(once(request("GET /", to = "evil.example:28090"))!!.startsWith("HTTP/1.1 403"))
        assertTrue(once(request("GET http://other.example/"))!!.startsWith("HTTP/1.1 400"))
        assertTrue(requests.isEmpty())
    }

    @Test
    fun redirectsAndCookiesBelongToTheRelay() {
        answer = { ok("", "Location: $target/next", "Set-Cookie: s=1; Domain=nas.local; Path=/", "Set-Cookie: t=2") to false }
        val got = once(request("GET /"))!!
        assertTrue(got, got.contains("Location: ${relay.origin}/next\r\n"))
        assertTrue(got, got.contains("Set-Cookie: s=1; Path=/\r\n"))
        assertTrue(got, got.contains("Set-Cookie: t=2\r\n"))
        answer = { ok("", "Location: ${target}0/next") to false }  // another port: another server
        assertTrue(once(request("GET /"))!!.contains("Location: ${target}0/next\r\n"))
    }

    @Test
    fun bodiesGoThroughBothWays() {
        connect().use { c ->
            c.ask(request("POST /a", "Content-Length: 5", body = "12345"))
            assertTrue(requests.last().endsWith("\r\n\r\n12345"))
            val chunks = "3\r\nabc\r\n0\r\n\r\n"
            answer = { "HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n$chunks" to false }
            assertTrue(c.ask(request("POST /b", "Transfer-Encoding: chunked", body = chunks))!!.endsWith("\r\n\r\n$chunks"))
            assertTrue(requests.last().endsWith("\r\n\r\n$chunks"))
            // no length: until the server closes
            answer = { "HTTP/1.0 200 OK\r\n\r\nall of it" to true }
            c.getOutputStream().write(request("GET /c").toByteArray())
            val rest = c.getInputStream().readBytes().toString(Charsets.ISO_8859_1)
            assertTrue(rest, rest.startsWith("HTTP/1.1 200 OK\r\n") && rest.endsWith("\r\n\r\nall of it"))
        }
    }

    @Test
    fun answersWithoutABodyDontHoldUpTheNext() {
        connect().use { c ->
            answer = { "HTTP/1.1 304 Not Modified\r\nETag: x\r\n\r\n" to false }
            assertTrue(c.ask(request("GET /a"))!!.startsWith("HTTP/1.1 304"))
            answer = { ok("hello") to false }
            assertTrue(c.ask(request("GET /b"))!!.endsWith("hello"))
        }
        assertEquals(1, connections)  // the same connection to the server
    }

    @Test
    fun aConnectionTheServerClosedIsOpenedAgain() {
        connect().use { c ->
            answer = { ok("one") to true }
            assertTrue(c.ask(request("GET /a"))!!.endsWith("one"))
            Thread.sleep(100)
            answer = { ok("two") to true }
            assertTrue(c.ask(request("GET /b"))!!.endsWith("two"))
            // a change is never sent over a used connection, and never twice
            assertTrue(c.ask(request("POST /c", "Content-Length: 1", body = "x"))!!.endsWith("two"))
        }
        assertEquals(listOf("GET /a", "GET /b", "POST /c"), requests.map { it.substringBefore(" HTTP") })
    }

    @Test
    fun aServerThatIsOffIsA502() {
        server.close()
        assertTrue(once(request("GET /"))!!.startsWith("HTTP/1.1 502"))
    }

    @Test
    fun everyServerHasItsOwnLastingAddress() {
        // fixed: with another address, everyone's saved books and logins are gone
        assertEquals("http://127.121.122.135:28090", Relay.address("http://192.168.1.20:8090"))
        assertNotEquals(Relay.address("http://a"), Relay.address("http://b"))
        assertEquals(relay, Relay.to(target))
    }
}
