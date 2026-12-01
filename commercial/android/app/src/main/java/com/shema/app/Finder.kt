package com.shema.app

import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.Inet4Address
import java.net.InetAddress
import java.net.SocketTimeoutException
import java.security.MessageDigest

/**
 * Finds the paired PC on the home Wi-Fi when its address changed (the router gave it a new one), without a server
 * in the middle: one UDP broadcast "SHEMA? <pair id>" on the PC's port; the PC answers "SHEMA! <pair id> <port>"
 * (server/discovery.py). The pair id is a hash of the access code, so the code never travels and another home's PC
 * never answers. The caller still checks the found address with a normal token request before using it.
 */
object Finder {
    fun pairId(token: String): String =
        MessageDigest.getInstance("SHA-256").digest(("shema-pair:$token").toByteArray())
            .joinToString("") { "%02x".format(it) }.substring(0, 16)

    /** the Wi-Fi network (not the VPN / mobile data), or null */
    fun wifi(c: Context): Network? = try {
        val cm = c.getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager
        cm.allNetworks.firstOrNull { cm.getNetworkCapabilities(it)?.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) == true }
    } catch (e: Exception) { null }

    private fun port(server: String): Int =
        Regex(":(\\d+)/?$").find(server.trimEnd('/'))?.groupValues?.get(1)?.toIntOrNull() ?: 8770

    /** broadcast addresses of the Wi-Fi network (subnet + 255.255.255.255) */
    private fun targets(c: Context, net: Network): List<InetAddress> {
        val out = mutableListOf<InetAddress>()
        try {
            val cm = c.getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager
            for (la in cm.getLinkProperties(net)?.linkAddresses ?: emptyList()) {
                val a = la.address as? Inet4Address ?: continue
                val p = la.prefixLength
                if (p !in 8..30) continue
                val ip = a.address.fold(0L) { acc, b -> (acc shl 8) or (b.toLong() and 0xff) }
                val bc = ip or ((1L shl (32 - p)) - 1)
                out += InetAddress.getByAddress(byteArrayOf((bc shr 24).toByte(), (bc shr 16).toByte(), (bc shr 8).toByte(), bc.toByte()))
            }
        } catch (e: Exception) { }
        out += InetAddress.getByName("255.255.255.255")
        return out.distinct()
    }

    /** "http://<ip>:<port>" of the PC that answered on this Wi-Fi, or null. Blocks up to [waitMs]; call off the main thread. */
    fun find(c: Context, waitMs: Int = 1500): String? {
        val token = Prefs.token(c)
        if (token.isEmpty()) return null
        val net = wifi(c) ?: return null
        val id = pairId(token)
        val port = port(Prefs.server(c))
        return try {
            DatagramSocket().use { s ->
                net.bindSocket(s)                               // over the Wi-Fi even when a VPN is the default network
                s.broadcast = true
                s.soTimeout = waitMs
                val msg = "SHEMA? $id".toByteArray()
                for (t in targets(c, net)) try { s.send(DatagramPacket(msg, msg.size, t, port)) } catch (e: Exception) { }
                val buf = ByteArray(256)
                val end = System.currentTimeMillis() + waitMs
                while (System.currentTimeMillis() < end) {
                    val pk = DatagramPacket(buf, buf.size)
                    try { s.receive(pk) } catch (e: SocketTimeoutException) { break }
                    val parts = String(pk.data, 0, pk.length, Charsets.US_ASCII).trim().split(" ")
                    if (parts.size == 3 && parts[0] == "SHEMA!" && parts[1] == id) {
                        val p = parts[2].toIntOrNull() ?: continue
                        val host = (pk.address as? Inet4Address)?.hostAddress ?: continue
                        return "http://$host:$p"
                    }
                }
                null
            }
        } catch (e: Exception) { null }
    }
}
