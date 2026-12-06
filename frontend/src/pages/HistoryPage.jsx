import React from "react";

const VERDICT_LABEL = {
  DANGER: "섭취 주의",
  CAUTION: "혼입 가능",
  SAFE: "안전",
  UNCERTAIN: "확인 필요",
};

// 서버는 UTC 시각을 'Z' 없이 저장하므로, UTC로 읽어서 사용자 시간대로 표시
function formatTime(createdAt) {
  if (!createdAt) return "";
  const iso = /[zZ]|[+-]\d\d:\d\d$/.test(createdAt) ? createdAt : `${createdAt}Z`;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return createdAt;
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getMonth() + 1}/${d.getDate()} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

// OCR 원문 대신, 판정에 맞는 한 줄 요약을 보여줌
function summarize(item) {
  const detected = item.result?.detected || [];
  const mine = detected.filter((d) => d.userAllergic).map((d) => d.allergen);
  const others = detected.filter((d) => !d.userAllergic).map((d) => d.allergen);

  switch (item.verdict) {
    case "DANGER":
      return `내 알레르기 ${mine.join(", ")} 포함`;
    case "CAUTION": {
      const notice = item.result?.cautionNotices?.length ? "같은 제조시설 안내 문구 있음" : "혼입 가능 성분 있음";
      return notice;
    }
    case "SAFE":
      return others.length
        ? `내 알레르기 없음 · 기타 성분 ${others.join(", ")}`
        : "내 알레르기 없음";
    default:
      return "성분표를 읽지 못했어요 · 다시 촬영 필요";
  }
}

export default function HistoryPage({ history }) {
  return (
    <section className="card">
      <h2>최근 검사 기록 ({history.length}건)</h2>
      {history.length === 0 ? (
        <p>아직 검사 기록이 없습니다.</p>
      ) : (
        <ul className="history-list">
          {history.map((item) => {
            const key = VERDICT_LABEL[item.verdict] ? item.verdict : "UNCERTAIN";
            return (
              <li key={item.requestId} className="history-item">
                <span className={`badge badge-${key.toLowerCase()}`}>{VERDICT_LABEL[key]}</span>{" "}
                <span className="history-summary">{summarize(item)}</span>{" "}
                <small className="history-time">{formatTime(item.createdAt)}</small>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
