import React from "react";
import { AlertTriangle, RotateCcw } from "lucide-react";

interface ErrorBoundaryProps {
  resetKey?: string | number;
  children: React.ReactNode;
}

interface ErrorBoundaryState {
  error: Error | null;
}

export class ErrorBoundary extends React.Component<ErrorBoundaryProps, ErrorBoundaryState> {
  state: ErrorBoundaryState = { error: null };

  static getDerivedStateFromError(error: Error): ErrorBoundaryState {
    return { error };
  }

  componentDidUpdate(prevProps: ErrorBoundaryProps) {
    if (this.state.error && prevProps.resetKey !== this.props.resetKey) {
      this.setState({ error: null });
    }
  }

  render() {
    if (this.state.error) {
      return (
        <div style={{ padding: 24 }}>
          <div
            className="hairline-panel"
            style={{
              padding: 18,
              maxWidth: 680,
              borderColor: "var(--negative)",
              display: "flex",
              flexDirection: "column",
              gap: 10,
            }}
          >
            <div style={{ display: "flex", alignItems: "center", gap: 8, color: "var(--negative)" }}>
              <AlertTriangle size={16} />
              <span className="section-kicker" style={{ color: "var(--negative)" }}>
                View Render Error Recovered
              </span>
            </div>
            <div className="mono-num" style={{ fontSize: 12.5, color: "var(--text-primary)" }}>
              {this.state.error.message || "Unexpected rendering error"}
            </div>
            <div>
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => this.setState({ error: null })}
              >
                <RotateCcw size={12} /> Reset View
              </button>
            </div>
          </div>
        </div>
      );
    }
    return this.props.children;
  }
}
