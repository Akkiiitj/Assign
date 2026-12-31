import React, { useEffect, useState } from "react";

const API_BASE = import.meta.env.VITE_API_BASE_URL || "/api";

export default function App() {
  const [token, setToken] = useState(sessionStorage.getItem("token") || "");
  const [email, setEmail] = useState("alice@demo.local");
  const [password, setPassword] = useState("DemoPass123!");
  const [me, setMe] = useState(null);
  const [jobs, setJobs] = useState([]);
  const [productName, setProductName] = useState("STEM Robotics Kit");
  const [stylePreset, setStylePreset] = useState("product-hero");
  const [msg, setMsg] = useState("");

  const headers = token ? { Authorization: `Bearer ${token}`, "Content-Type": "application/json" } : { "Content-Type": "application/json" };

  const refresh = async () => {
    if (!token) return;
    const [m, j] = await Promise.all([
      fetch(`${API_BASE}/me`, { headers }),
      fetch(`${API_BASE}/jobs`, { headers }),
    ]);
    if (m.ok) setMe(await m.json());
    if (j.ok) setJobs((await j.json()).jobs || []);
  };

  useEffect(() => {
    refresh();
    const id = setInterval(refresh, 3000);
    return () => clearInterval(id);
  }, [token]);

  const login = async (e) => {
    e.preventDefault();
    setMsg("");
    const res = await fetch(`${API_BASE}/auth/login`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email, password }),
    });
    const data = await res.json();
    if (!res.ok) return setMsg(data.detail || "Login failed");
    sessionStorage.setItem("token", data.access_token);
    setToken(data.access_token);
  };

  const generate = async (e) => {
    e.preventDefault();
    setMsg("");
    const res = await fetch(`${API_BASE}/generate`, {
      method: "POST",
      headers: { ...headers, "Idempotency-Key": crypto.randomUUID() },
      body: JSON.stringify({ product_name: productName, style_preset: stylePreset }),
    });
    const data = await res.json();
    if (!res.ok) return setMsg(data.detail || "Failed");
    setMsg(`Queued job ${data.job_id}`);
    refresh();
  };

  if (!token) {
    return (
      <div style={{ fontFamily: "system-ui", maxWidth: 380, margin: "4rem auto" }}>
        <h2>EduAd Studio Lite</h2>
        <form onSubmit={login} style={{ display: "grid", gap: 10 }}>
          <input value={email} onChange={(e) => setEmail(e.target.value)} placeholder="Email" />
          <input value={password} type="password" onChange={(e) => setPassword(e.target.value)} placeholder="Password" />
          <button type="submit">Sign In</button>
        </form>
        {msg && <p style={{ color: "crimson" }}>{msg}</p>}
      </div>
    );
  }

  return (
    <div style={{ fontFamily: "system-ui", maxWidth: 760, margin: "2rem auto" }}>
      <header style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
        <h2>EduAd Studio Lite</h2>
        <div>
          <span>{me?.email} • <b>{me?.credit_balance ?? "-"} credits</b></span>{" "}
          <button onClick={() => { sessionStorage.removeItem("token"); setToken(""); }}>Logout</button>
        </div>
      </header>
      <form onSubmit={generate} style={{ display: "flex", gap: 8, margin: "1rem 0" }}>
        <input value={productName} onChange={(e) => setProductName(e.target.value)} placeholder="Product name" style={{ flex: 1 }} />
        <select value={stylePreset} onChange={(e) => setStylePreset(e.target.value)}>
          <option value="product-hero">product-hero</option>
          <option value="minimal-clean">minimal-clean</option>
          <option value="bold-sale">bold-sale</option>
          <option value="educator-explainer">educator-explainer</option>
        </select>
        <button type="submit">Generate Ad (10 cr)</button>
      </form>
      {msg && <p>{msg}</p>}
      <table border="1" cellPadding="6" style={{ width: "100%", borderCollapse: "collapse" }}>
        <thead><tr><th>Job ID</th><th>Product</th><th>Status</th><th>Cost</th><th>Artifact</th></tr></thead>
        <tbody>
          {jobs.map((j) => (
            <tr key={j.id}>
              <td><code>{j.id.slice(0, 8)}</code></td>
              <td>{j.product_name}</td>
              <td>{j.status}</td>
              <td>{j.credit_cost}</td>
              <td>{j.download_url ? <a href={j.download_url} target="_blank" rel="noreferrer">Download</a> : "-"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}