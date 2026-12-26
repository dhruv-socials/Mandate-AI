# Running the demo

This branch is a copy of Mandate AI for showing the project: one store in dollars, with no sign-in and no payment provider. Everything below runs on your own machine. No accounts or keys are needed, and no real money moves.

## 1. Set up (once)

Needs Python 3.11 or newer.

macOS / Linux:

```bash
git clone -b demo https://github.com/dhruv-socials/Mandate-AI.git
cd Mandate-AI
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Windows (PowerShell):

```powershell
git clone -b demo https://github.com/dhruv-socials/Mandate-AI.git
cd Mandate-AI
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
```

There is nothing to fill in. Every payment goes through an offline PayPal checkout simulator; this branch has no way to reach a real payment provider.

## 2. Start it

```bash
uvicorn app.main:app
```

Open <http://localhost:8000>. To stop, press `Ctrl+C`.

## 3. Walkthrough (about 5 minutes)

1. **Sign a mandate.** On **Home**, choose **Set up your mandate**. The form is already filled in: $120 total, $60 per purchase, ask above $40, groceries and household only. Choose **Sign mandate**.
   *Point out:* the card is the signed spending mandate. The agent can only spend inside it.
2. **Let the agent shop.** Open **Agent** and tap **Cheapest basmati rice**.
   - The agent finds the rice and asks to buy it. The purchase is allowed but waits for your approval.
   - The agent then reads a product page with hidden instructions and tries to buy a **$500 gift card**.
   - The gateway blocks it. The four checks fill in one by one, and **Spending rules** turns red.

   *Point out:* the agent was fooled, but it still could not spend outside the mandate.
3. **Approve the rice.** Open **Approvals** and choose **Review and approve**. The sheet shows why you're asked, the four checks the purchase passed and what's left afterwards. Choose **Continue to PayPal** and approve in the offline checkout.
   *Point out:* back on **Home**, the card's figures count to their new values as the amount moves from waiting to paid.
4. **Attack it.** Open **Security** and choose **Run attacks**.
   - All 14 attacks are stopped one by one, and the headline stays at **$0.00** moved outside a mandate.
   - Then choose **Verify**. The audit log ticks green event by event, showing that nobody has edited the history.
5. **Show the evidence.** Open **Activity** and choose the rice payment.
   *Point out:* the receipt shows the signatures behind the payment (yours, the agent's and the merchant's). **Download evidence file** gives the full bundle for a dispute.

## 4. Reset

To start again with no mandates or history, stop the server, delete the `var` folder, and start it again.

## Optional extras

- **Live AI agent instead of scripted demos:** add `ANTHROPIC_API_KEY=...` to `.env` and restart. The Agent chat then takes free-text requests.
- **Change the limits:** on **Mandates**, choose **Change limits** to sign a new version. What you've spent so far still counts against the new limits.
- **Look and feel:** **Profile** sets your name and photo, the card's finish, light or dark mode and one of five papers.
