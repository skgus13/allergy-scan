import React from "react";
import AllergenSelector from "../components/AllergenSelector";

export default function HomePage({
  allergenList,
  selectedAllergens,
  onToggleAllergen,
  onSaveAllergens,
}) {
  return (
    <AllergenSelector
      allergenList={allergenList}
      selectedAllergens={selectedAllergens}
      onToggle={onToggleAllergen}
      onSave={onSaveAllergens}
    />
  );
}
