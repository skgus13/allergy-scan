import React from "react";

export default function HistoryPage({ history }) {
  return (
    <section className="card">
      <h2>최근 검사 기록 ({history.length}건)</h2>
      {history.length === 0 ? (
        <p>아직 검사 기록이 없습니다.</p>
      ) : (
        <ul className="history-list">
          {history.map((item) => (
            <li key={item.requestId}>
              <strong>[{item.verdict}]</strong> {item.ocrText.slice(0, 50)}...{" "}
              <small>({item.createdAt})</small>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
