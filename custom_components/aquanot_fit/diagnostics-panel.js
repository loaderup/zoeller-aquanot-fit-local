class AquaNotFitDiagnosticsPanel extends HTMLElement {
  constructor() {
    super();
    const root = this.attachShadow({ mode: "open" });
    root.innerHTML = `
      <style>
        :host { display: block; color: var(--primary-text-color); }
        header {
          display: flex; align-items: center; gap: 12px; padding: 8px 16px;
          background: var(--app-header-background-color, var(--primary-background-color));
          color: var(--app-header-text-color, var(--primary-text-color));
        }
        h1 { font-size: 20px; margin: 0; font-weight: 500; }
        main { max-width: 40rem; margin: 0 auto; padding: 24px 16px; }
        section {
          padding: 24px; background: var(--card-background-color, var(--primary-background-color));
          border: 1px solid var(--divider-color); border-radius: var(--ha-card-border-radius, 12px);
        }
        h2 { font-size: 18px; margin: 0 0 12px; }
        p { line-height: 1.55; margin: 0 0 18px; }
        button { font: inherit; min-height: 44px; cursor: pointer; }
        button:focus-visible { outline: 2px solid var(--primary-color); outline-offset: 3px; }
        #menu { background: none; border: 0; color: inherit; font-size: 22px; min-width: 44px; }
        #download {
          border: 0; border-radius: 8px; padding: 8px 16px;
          color: var(--text-primary-color, white); background: var(--primary-color);
        }
        #download:disabled { opacity: 0.65; cursor: wait; }
        #status { margin: 12px 0 0; }
        #status:empty { display: none; }
      </style>
      <header>
        <button id="menu" type="button" aria-label="Toggle Home Assistant sidebar">&#9776;</button>
        <h1>AquaNot Diagnostics</h1>
      </header>
      <main>
        <section aria-labelledby="heading">
          <h2>Download a shareable report</h2>
          <p>The JSON file contains firmware versions, connection states, and poll summaries.</p>
          <button id="download" type="button" disabled>Download diagnostics</button>
          <p id="status" role="status"></p>
        </section>
      </main>`;
    this.downloadButton = root.getElementById("download");
    this.status = root.getElementById("status");
    root.getElementById("menu").addEventListener("click", () => {
      this.dispatchEvent(new Event("hass-toggle-menu", { bubbles: true, composed: true }));
    });
    this.downloadButton.addEventListener("click", () => this.download());
    this.downloading = false;
  }

  set hass(value) {
    this.homeAssistant = value;
    this.downloadButton.disabled = this.downloading || !value;
  }

  async download() {
    if (this.downloading || !this.homeAssistant) return;
    this.downloading = true;
    this.downloadButton.disabled = true;
    this.status.textContent = "Preparing download…";
    try {
      const report = await this.homeAssistant.callWS({ type: "aquanot_fit/diagnostics" });
      const blob = new Blob([JSON.stringify(report, null, 2) + "\n"], {
        type: "application/json",
      });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = "aquanot-fit-diagnostics.json";
      this.shadowRoot.appendChild(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 30_000);
      this.status.textContent = "Diagnostics downloaded.";
    } catch {
      this.status.textContent = "Could not download diagnostics. Check your connection and try again.";
    } finally {
      this.downloading = false;
      this.downloadButton.disabled = !this.homeAssistant;
    }
  }
}

customElements.define("aquanot-fit-diagnostics-panel", AquaNotFitDiagnosticsPanel);
