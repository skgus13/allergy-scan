import React from "react";

export default function AllergenSelector({
  allergenList,
  selectedAllergens,
  onToggle,
  onSave,
}) {
  return (
    <section className="card">
      <h2>확인할 알레르기 성분</h2>
      <div className="chip-grid">
        {allergenList.map((item) => {
          const active = selectedAllergens.includes(item);
          return (
            <button
              key={item}
              type="button"
              className={`chip ${active ? "active" : ""}`}
              onClick={() => onToggle(item)}
            >
              {active ? "✓ " : ""}
              {item}
            </button>
          );
        })}
      </div>
      <button type="button" className="btn-secondary" onClick={onSave}>
        선택한 알레르기 저장 ({selectedAllergens.length}개)
      </button>
    </section>
  );
}
