using System;
using System.Configuration;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Security.Principal;
using System.Text.RegularExpressions;
using System.Web;

// The gateway asserts the caller to Python. It supports Windows login or an IPv4-restricted pilot.
public sealed class LaptopListGateway : IHttpHandler
{
    private static readonly Regex ReadRoutes = new Regex(
        @"^/(?:app\.js|style\.css|api/(?:overview|bi|history|log|backup|inventory\.csv|people\.csv|workbook\.xlsx))?$");
    private static readonly Regex WriteRoutes = new Regex(
        @"^/api/(?:commands|preview|compare)$");
    private static readonly string[] ResponseHeaders = {
        "Content-Disposition", "Content-Security-Policy", "X-Content-Type-Options"
    };

    public bool IsReusable { get { return true; } }

    public void ProcessRequest(HttpContext context)
    {
        var req = context.Request;
        var res = context.Response;
        res.TrySkipIisCustomErrors = true;
        res.SuppressFormsAuthenticationRedirect = true;
        res.Cache.SetCacheability(HttpCacheability.NoCache);
        res.Cache.SetNoStore();

        bool admin = false;
        string actor;
        string pilotNetwork = ConfigurationManager.AppSettings["LaptopListPilotNetwork"];
        if (!String.IsNullOrEmpty(pilotNetwork))
        {
            if (!req.IsSecureConnection || !InPilotNetwork(req.UserHostAddress, pilotNetwork))
            {
                res.StatusCode = 403;
                return;
            }
            actor = "Network pilot (" + req.UserHostAddress + ")";
        }
        else
        {
            var user = context.User as WindowsPrincipal;
            if (user == null || !user.Identity.IsAuthenticated)
            {
                res.StatusCode = 401;
                return;
            }
            admin = user.IsInRole(WindowsBuiltInRole.Administrator);
            string team = ConfigurationManager.AppSettings["LaptopListTeam"];
            if (!admin && (String.IsNullOrEmpty(team) || !user.IsInRole(team)))
            {
                res.StatusCode = 403;
                res.Write("Your Windows account is outside the LaptopList access group.");
                return;
            }
            actor = user.Identity.Name;
        }

        bool post = req.HttpMethod == "POST";
        string path = req.Url.AbsolutePath;
        if (!(post ? WriteRoutes.IsMatch(path) : req.HttpMethod == "GET" && ReadRoutes.IsMatch(path)))
        {
            res.StatusCode = 404;
            return;
        }
        var backend = (HttpWebRequest)WebRequest.Create("http://127.0.0.1:18476" + path + req.Url.Query);
        backend.Proxy = null;
        backend.AllowAutoRedirect = false;
        backend.Method = req.HttpMethod;
        backend.Timeout = 120000;
        backend.ReadWriteTimeout = 120000;
        backend.Headers["X-LaptopList-Gateway"] = File.ReadAllText(
            ConfigurationManager.AppSettings["LaptopListGatewayKey"]).Trim();
        backend.Headers["X-LaptopList-Actor"] = actor;
        backend.Headers["X-LaptopList-Admin"] = admin ? "1" : "0";
        try
        {
            if (post)
            {
                backend.Headers["Origin"] = req.Headers["Origin"] ?? String.Empty;
                backend.Headers["X-LaptopList"] = req.Headers["X-LaptopList"] ?? String.Empty;
                backend.ContentType = req.ContentType;
                backend.ContentLength = req.ContentLength;
                backend.AllowWriteStreamBuffering = false;
                using (Stream destination = backend.GetRequestStream())
                    req.InputStream.CopyTo(destination);
            }
            HttpWebResponse reply;
            try { reply = (HttpWebResponse)backend.GetResponse(); }
            catch (WebException e)
            {
                reply = e.Response as HttpWebResponse;
                if (reply == null) throw;
            }
            using (reply)
            {
                res.StatusCode = (int)reply.StatusCode;
                res.ContentType = reply.ContentType;
                foreach (string header in ResponseHeaders)
                    if (reply.Headers[header] != null) res.Headers[header] = reply.Headers[header];
                using (Stream body = reply.GetResponseStream()) body.CopyTo(res.OutputStream);
            }
        }
        catch (WebException)
        {
            res.StatusCode = 502;
            res.Write("The LaptopList backend is unavailable.");
        }
    }

    private static bool InPilotNetwork(string client, string cidr)
    {
        string[] fields = cidr.Split('/');
        int bits;
        IPAddress remote, network;
        if (fields.Length != 2 || !Int32.TryParse(fields[1], out bits) || bits < 1 || bits > 32 ||
            !IPAddress.TryParse(fields[0], out network) || network.AddressFamily != AddressFamily.InterNetwork ||
            !IPAddress.TryParse(client, out remote))
            return false;
        if (remote.IsIPv4MappedToIPv6) remote = remote.MapToIPv4();
        if (remote.AddressFamily != AddressFamily.InterNetwork) return false;
        byte[] source = remote.GetAddressBytes(), allowed = network.GetAddressBytes();
        for (int i = 0; bits > 0; i++, bits -= 8)
            if ((source[i] ^ allowed[i]) >> Math.Max(0, 8 - bits) != 0) return false;
        return true;
    }
}
