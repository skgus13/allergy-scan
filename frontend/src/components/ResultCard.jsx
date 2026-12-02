import React from "react";
import BoundingBoxOverlay from "./BoundingBoxOverlay";

const VERDICT_META = {
  DANGER: {
    label: "섭취 주의",
    description:
      "설정한 알레르기 성분이 원재료 또는 알레르기 표시란에서 감지되었습니다.",
  },
  CAUTION: {
    label: "혼입 가능",
    description:
      "직접 함유는 확인되지 않았으나, 같은 제조시설 등 교차 오염 안내 문구에서 주의 성분이 감지되었습니다.",
  },
  SAFE: {
    label: "안전",
    description: "설정한 알레르기 성분이 감지되지 않았습니다.",
  },
  UNCERTAIN: {
    label: "확인 필요",
    description:
      "글자 인식 신뢰도가 낮아 정확한 판별이 어렵습니다. 밝은 곳에서 성분표에 초점을 맞춰 다시 촬영해 주세요.",
  },
};

export default function ResultCard({ result, previewUrl }) {
  if (!result) return null;

  const verdictKey = VERDICT_META[result.verdict] ? result.verdict : "UNCERTAIN";
  const verdictInfo = VERDICT_META[verdictKey];
  const verdictClass = verdictKey.toLowerCase();

  return (
    <section className={`card verdict-${verdictClass}`}>
      <h2>
        판정 결과:{" "}
        <span className={`badge badge-${verdictClass}`}>
          {verdictInfo.label} ({verdictKey})
        </span>{" "}
        <small className="confidence-text">
          (신뢰도: {Math.round(result.confidence * 100)}%)
        </small>
      </h2>

      <div className={`verdict-guide verdict-guide-${verdictClass}`}>
        <p>{verdictInfo.description}</p>
        {verdictKey === "UNCERTAIN" && (
          <p className="retake-tip">
            📸 재촬영 팁: 빛 반사를 피하고 성분표 전체가 화면에 크게 들어오도록 찍어주세요.
          </p>
        )}
      </div>

      <p className="disclaimer">
        ⚠️ 본 결과는 참고용이며, 최종 판단은 반드시 포장지 원문을 확인하세요.
      </p>

      <BoundingBoxOverlay
        previewUrl={previewUrl}
        imageWidth={result.imageWidth}
        imageHeight={result.imageHeight}
        detected={result.detected}
      />

      <h3>감지된 알레르기 성분 ({result.detected.length}건)</h3>
      <ul className="detected-list">
        {result.detected.map((d, idx) => (
          <li key={idx} className={d.userAllergic ? "danger-item" : ""}>
            <strong>{d.allergen}</strong> (매칭: &ldquo;{d.matchedText}&rdquo;, 출처: {d.source})
            {d.userAllergic && <span className="tag-danger">내 알레르기 위험!</span>}
          </li>
        ))}
      </ul>

      {result.cautionNotices?.length > 0 && (
        <div className="caution-box">
          <strong>교차 오염 안내 문구:</strong>
          <ul>
            {result.cautionNotices.map((n, i) => (
              <li key={i}>{n}</li>
            ))}
          </ul>
        </div>
      )}

      <details>
        <summary>추출된 OCR 원문 보기</summary>
        <pre className="ocr-pre">{result.ocrText}</pre>
      </details>
    </section>
  );
}
