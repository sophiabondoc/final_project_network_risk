"""Data analysis for the Network Device Inventory and Risk Scorer.

Idea: generate a realistic synthetic fleet of devices, score each one with the
project's own rule-based scorer (asset_risk.py), then ask scikit-learn:
  1. Can a model PREDICT the risk level from the raw facts?  (classification)
  2. Can a model RECOVER the point values we hard-coded?     (regression)
  3. Which factors matter most, and where do models make mistakes?

NOTE: labels come from our own rules, so this measures how learnable and
consistent the scoring is -- NOT how well it predicts real-world breaches.
"""

import random

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestClassifier, RandomForestRegressor
from sklearn.linear_model import LinearRegression, LogisticRegression
from sklearn.metrics import (ConfusionMatrixDisplay, accuracy_score,
                             mean_absolute_error, r2_score)
from sklearn.model_selection import cross_val_score, train_test_split
from sklearn.tree import DecisionTreeClassifier, export_text

from asset_risk import Asset, PATCH_STATUSES

SEED = 42
N_DEVICES = 2000
LEVELS = ["Low", "Medium", "High", "Critical"]

OPERATING_SYSTEMS = {  # (name, how common in a typical fleet)
    "Windows 11": 20, "Windows 10": 25, "Windows Server 2019": 8,
    "Ubuntu 22.04": 12, "macOS 14": 10, "Windows 8": 3, "Windows 7": 6,
    "Windows XP": 2, "Windows Server 2008": 4, "Legacy embedded Linux": 5,
    "Unsupported firmware": 5,
}
SERVICES = ["https", "http", "ssh", "rdp", "smb", "ftp", "telnet",
            "mysql", "postgres", "snmp", "vnc"]  # snmp/vnc are not in the rule table
PATCH_WEIGHTS = [45, 25, 10, 20]  # Current, Behind, Unknown, Overdue


def make_fleet(n: int, seed: int = SEED) -> pd.DataFrame:
    rng = random.Random(seed)
    os_names, os_w = zip(*OPERATING_SYSTEMS.items())
    rows = []
    for i in range(n):
        services = rng.sample(SERVICES, k=rng.choices([0, 1, 2, 3, 4, 5],
                                                      [3, 25, 30, 22, 12, 8])[0])
        asset = Asset(f"device-{i}", rng.choices(os_names, os_w)[0], services,
                      rng.choices(PATCH_STATUSES, PATCH_WEIGHTS)[0])
        result = asset.risk_assessment()
        rows.append({"os": asset.operating_system, "patch": asset.patch_status,
                     **{f"svc_{s}": int(s in asset.services) for s in SERVICES},
                     "score": result["score"], "level": result["level"]})
    return pd.DataFrame(rows)


def main() -> None:
    df = make_fleet(N_DEVICES)
    print("=== 1. THE DATASET ===")
    print(f"{len(df)} devices, {df.shape[1] - 2} features")
    print("\nRisk level counts:\n", df["level"].value_counts().reindex(LEVELS).to_string())
    print(f"\nScore: mean={df.score.mean():.1f}  min={df.score.min()}  max={df.score.max()}")
    print("\nAverage score by patch status:\n",
          df.groupby("patch").score.mean().round(1).reindex(PATCH_STATUSES).to_string())

    X = pd.get_dummies(df.drop(columns=["score", "level"]), columns=["os", "patch"]).astype(int)
    y_cls, y_reg = df["level"], df["score"]
    X_tr, X_te, yc_tr, yc_te, yr_tr, yr_te = train_test_split(
        X, y_cls, y_reg, test_size=0.25, random_state=SEED, stratify=y_cls)

    print("\n=== 2. CLASSIFICATION: predict the risk LEVEL ===")
    models = {
        "Logistic Regression": LogisticRegression(max_iter=2000),
        "Decision Tree (depth 8)": DecisionTreeClassifier(max_depth=8, random_state=SEED),
        "Random Forest": RandomForestClassifier(n_estimators=200, random_state=SEED),
    }
    fitted = {}
    for name, m in models.items():
        m.fit(X_tr, yc_tr)
        cv = cross_val_score(m, X, y_cls, cv=5).mean()
        fitted[name] = m
        print(f"{name:<26} test acc = {accuracy_score(yc_te, m.predict(X_te)):.3f}   5-fold CV = {cv:.3f}")

    rf = fitted["Random Forest"]
    pred = rf.predict(X_te)
    wrong = yc_te != pred
    print(f"\nRandom Forest misclassified {wrong.sum()} of {len(yc_te)} test devices.")
    if wrong.sum():
        err_scores = yr_te[wrong]
        edges = np.array([25, 50, 75])
        near = np.min(np.abs(err_scores.values[:, None] - edges[None, :]), axis=1) <= 3
        print(f"  {near.mean():.0%} of the errors have a true score within 3 points of a level boundary.")

    fig, ax = plt.subplots(figsize=(5.5, 5))
    ConfusionMatrixDisplay.from_predictions(yc_te, pred, labels=LEVELS, ax=ax, cmap="Blues", colorbar=False)
    ax.set_title("Random Forest: predicted vs. actual risk level")
    fig.tight_layout(); fig.savefig("fig1_confusion_matrix.png", dpi=160); plt.close(fig)

    print("\n=== 3. WHAT DOES THE MODEL THINK MATTERS? (feature importance) ===")
    imp = pd.Series(rf.feature_importances_, index=X.columns).sort_values(ascending=False)
    print(imp.head(8).round(3).to_string())
    top = imp.head(10)[::-1]
    fig, ax = plt.subplots(figsize=(7, 4.5))
    ax.barh(top.index, top.values, color="#2b6cb0")
    ax.set_xlabel("Importance"); ax.set_title("Top 10 risk factors (Random Forest)")
    fig.tight_layout(); fig.savefig("fig2_feature_importance.png", dpi=160); plt.close(fig)

    print("\n=== 4. A DECISION TREE YOU CAN READ (depth 3) ===")
    small = DecisionTreeClassifier(max_depth=3, random_state=SEED).fit(X_tr, yc_tr)
    print(export_text(small, feature_names=list(X.columns)))

    print("=== 5. REGRESSION: predict the exact SCORE ===")
    lin = LinearRegression().fit(X_tr, yr_tr)
    rfr = RandomForestRegressor(n_estimators=200, random_state=SEED).fit(X_tr, yr_tr)
    for name, m in [("Linear Regression", lin), ("Random Forest Regressor", rfr)]:
        p = m.predict(X_te)
        print(f"{name:<24} R2 = {r2_score(yr_te, p):.3f}   MAE = {mean_absolute_error(yr_te, p):.2f} points")

    coef = pd.Series(lin.coef_, index=X.columns)
    patch_c = {c: coef[c] for c in coef.index if c.startswith("patch_")}
    base = patch_c["patch_Current"]
    print("\nPatch coefficients, relative to 'Current' (we hard-coded 0 / 15 / 20 / 30):")
    for k in ["patch_Current", "patch_Behind", "patch_Unknown", "patch_Overdue"]:
        print(f"  {k:<15} learned {patch_c[k] - base:5.1f}")
    print("\nService coefficients (we hard-coded the 'true' value in brackets):")
    from asset_risk import SERVICE_RISK
    rows = []
    for s in SERVICES:
        true = SERVICE_RISK.get(s, 4)
        rows.append((s, true, coef[f"svc_{s}"]))
        print(f"  {s:<9} learned {coef[f'svc_{s}']:5.1f}   [{true}]")
    fig, ax = plt.subplots(figsize=(5.5, 5))
    t, l = [r[1] for r in rows], [r[2] for r in rows]
    ax.scatter(t, l, s=70, color="#c05621"); lim = max(t) + 3
    ax.plot([0, lim], [0, lim], "--", color="gray", label="perfect recovery")
    for s, a, b in rows: ax.annotate(s, (a, b), textcoords="offset points", xytext=(5, 4), fontsize=8)
    ax.set_xlabel("Points we hard-coded"); ax.set_ylabel("Points the model learned")
    ax.set_title("Did linear regression rediscover our rules?"); ax.legend()
    fig.tight_layout(); fig.savefig("fig3_learned_vs_true_points.png", dpi=160); plt.close(fig)


if __name__ == "__main__":
    main()
