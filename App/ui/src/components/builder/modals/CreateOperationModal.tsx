import { useState } from "react";
import {
  finalizeAttributiveLabelInput,
  sanitizeAttributiveLabelInput
} from "@pona-flow/authoring";
import { Picker } from "../Picker";
import { ModalBackdrop } from "../../modals/ModalBackdrop";

export const CREATE_NEW_GROUP = "__new_group__";

export type SaveAsSequenceVariant = "step" | "schema" | "query";

export interface CreateOperationFormValues {
  name: string;
  groupTitle: string;
  description?: string;
}

interface CreateOperationModalProps {
  onCancel: () => void;
  onSave: (values: CreateOperationFormValues) => void;
  saving?: boolean;
  initialName?: string;
  existingGroups?: string[];
  takenSequenceNames?: string[];
  variant?: SaveAsSequenceVariant;
  /** A join is saved as a STEP; it is not filed as a one-step sequence. */
  joinStep?: boolean;
}

const VARIANT_HINT: Record<SaveAsSequenceVariant, string> = {
  step: "create this step and add a one-step sequence in the active space.",
  schema:
    "save this create-schema query as a reusable one-step sequence. running it mints a schema; it does not publish the schema you are editing.",
  query: "save this query as a one-step sequence in the active space."
};

export function CreateOperationModal({
  onCancel,
  onSave,
  saving = false,
  initialName = "",
  existingGroups = [],
  takenSequenceNames = [],
  variant = "query",
  joinStep = false
}: CreateOperationModalProps) {
  const [name, setName] = useState(() => finalizeAttributiveLabelInput(initialName));
  const [description, setDescription] = useState("");
  const [groupChoice, setGroupChoice] = useState("");
  const [newGroupTitle, setNewGroupTitle] = useState("");
  const [error, setError] = useState<string | null>(null);

  const isNewGroup = groupChoice === CREATE_NEW_GROUP;
  const groupTitle = (isNewGroup ? newGroupTitle : groupChoice).trim();

  function save() {
    const trimmedName = finalizeAttributiveLabelInput(name);
    if (!trimmedName) {
      setError("query name is required.");
      return;
    }
    if (isNewGroup && !groupTitle) {
      setError("group title is required.");
      return;
    }
    if (takenSequenceNames.includes(trimmedName.trim().toLowerCase())) {
      setError(`a sequence named "${trimmedName}" already exists.`);
      return;
    }
    onSave({
      name: trimmedName,
      groupTitle,
      description: description.trim() || undefined
    });
  }

  return (
    <ModalBackdrop onClick={saving ? undefined : onCancel}>
      <div
        className="builderModalPanel"
        data-testid="modal-create-operation"
        onClick={(e) => e.stopPropagation()}
      >
        <h2 style={{ marginTop: 0 }}>save as sequence</h2>
        <p className="muted" style={{ marginTop: 0, fontSize: 12 }}>
          {joinStep
            ? "save this join step. a join needs inbound steps, so it is not added as a one-step sequence."
            : VARIANT_HINT[variant]}
        </p>

        <div className="builderFormFieldset">
          <div className="builderRow">
            <div className="builderField">
              <label>name</label>
              <input
                autoFocus
                value={name}
                placeholder="query name"
                disabled={saving}
                onChange={(e) => {
                  setName(sanitizeAttributiveLabelInput(e.target.value));
                  setError(null);
                }}
                onBlur={(e) => setName(finalizeAttributiveLabelInput(e.target.value))}
                onKeyDown={(e) => {
                  if (e.key === "Enter") save();
                }}
              />
            </div>
          </div>

          <div className="builderRow">
            <div className="builderField">
              <label>group title</label>
              {isNewGroup ? (
                <div className="createSequenceNewGroup">
                  <input
                    autoFocus
                    value={newGroupTitle}
                    placeholder="new group title"
                    disabled={saving}
                    onChange={(e) => {
                      setNewGroupTitle(e.target.value);
                      setError(null);
                    }}
                  />
                  <button
                    type="button"
                    className="createSequenceClearBtn"
                    aria-label="back to group list"
                    disabled={saving}
                    onClick={() => {
                      setGroupChoice("");
                      setNewGroupTitle("");
                    }}
                  >
                    ×
                  </button>
                </div>
              ) : (
                <Picker
                  value={groupChoice}
                  placeholder="no group"
                  disabled={saving}
                  options={[
                    { value: "", label: "no group" },
                    ...existingGroups.map((group) => ({ value: group, label: group }))
                  ]}
                  createLabel="+ new group title"
                  onCreate={() => setGroupChoice(CREATE_NEW_GROUP)}
                  onSelect={(value) => {
                    setGroupChoice(value);
                    setError(null);
                  }}
                />
              )}
            </div>
          </div>

          <div className="builderRow">
            <div className="builderField">
              <label>description (optional)</label>
              <textarea
                value={description}
                rows={2}
                placeholder="what this sequence does. shown to MCP agents as the tool description."
                disabled={saving}
                onChange={(e) => {
                  setDescription(e.target.value);
                  setError(null);
                }}
              />
            </div>
          </div>

          {error ? <p className="builderCheckMsg error">{error}</p> : null}
        </div>

        <div className="builderModalActions">
          <button
            type="button"
            className="builderTinyBtn"
            data-testid="modal-cancel-btn"
            disabled={saving}
            onClick={onCancel}
          >
            cancel
          </button>
          <button
            type="button"
            className="btnPrimary"
            data-testid="modal-confirm-btn"
            disabled={saving}
            onClick={save}
          >
            {saving ? "saving…" : "save sequence"}
          </button>
        </div>
      </div>
    </ModalBackdrop>
  );
}
