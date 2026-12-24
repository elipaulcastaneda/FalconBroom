import React from 'react'

export default function FinancialMatchCounts({ counts }) {
  if (!counts) return null
  return <div>
    Before join / joined input: blank keys {counts.left_blank_keys} / {counts.right_blank_keys}; duplicate rows {counts.left_duplicate_rows} / {counts.right_duplicate_rows}; invalid amounts {counts.left_invalid_amounts} / {counts.right_invalid_amounts}; unmatched keys {counts.left_unmatched_keys} / {counts.right_unmatched_keys}; amount differences {counts.amount_differences}.
  </div>
}
