import { Component, onMounted, onWillStart, onWillUnmount, status, useRef, useState } from "@odoo/owl";
import { loadBundle } from "@web/core/assets";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { Layout } from "@web/search/layout";
import { standardActionServiceProps } from "@web/webclient/actions/action_service";

const BUDGET_UPDATED = "hospital_budget/updated";

/**
 * Real-time spending dashboard.
 *
 * Shows the cumulative spending of the selected budget per day against the
 * plan. When a timesheet of a budget changes, the server pushes
 * "hospital_budget/updated" over the bus to finance and to the head of the
 * budget's department; the open dashboards then reload the chart. No timer
 * polls the server.
 *
 * Everything set up on mount - the bus subscription and the Chart.js
 * instance - is released on unmount, so a closed dashboard leaves nothing
 * behind.
 */
export class BudgetDashboard extends Component {
    static template = "hospital_budget.BudgetDashboard";
    static components = { Layout };
    static props = { ...standardActionServiceProps };

    setup() {
        this.orm = useService("orm");
        this.busService = useService("bus_service");
        this.canvasRef = useRef("chart");
        this.display = { controlPanel: {} };
        this.state = useState({ budgets: [], budgetId: null, data: null });
        this.chart = null;
        this.refreshing = false;
        this.refreshPending = false;
        // same function object for subscribe and unsubscribe
        this.onBudgetUpdated = this.onBudgetUpdated.bind(this);

        onWillStart(async () => {
            await loadBundle("web.chartjs_lib");
            this.state.budgets = await this.orm.searchRead("hospital.budget", [], ["name"]);
            this.state.budgetId = this.state.budgets.length ? this.state.budgets[0].id : null;
            await this.loadData();
        });

        onMounted(() => {
            this.renderChart();
            this.busService.subscribe(BUDGET_UPDATED, this.onBudgetUpdated);
            this.busService.start();
        });

        onWillUnmount(() => {
            this.busService.unsubscribe(BUDGET_UPDATED, this.onBudgetUpdated);
            if (this.chart) {
                this.chart.destroy();
                this.chart = null;
            }
        });
    }

    async loadData() {
        this.state.data = this.state.budgetId
            ? await this.orm.call("hospital.budget", "get_chart_data", [this.state.budgetId])
            : null;
    }

    /**
     * Reload the chart. During a shift change notifications arrive in bursts:
     * while a reload is running, further notifications only mark one more
     * reload as pending instead of sending a request each.
     */
    async refresh() {
        if (this.refreshing) {
            this.refreshPending = true;
            return;
        }
        this.refreshing = true;
        try {
            do {
                this.refreshPending = false;
                await this.loadData();
                if (status(this) === "destroyed") {
                    return;
                }
                this.renderChart();
            } while (this.refreshPending);
        } finally {
            this.refreshing = false;
        }
    }

    onBudgetUpdated(payload) {
        if (payload.budget_id === this.state.budgetId) {
            this.refresh();
        }
    }

    onBudgetChange(ev) {
        this.state.budgetId = parseInt(ev.target.value, 10);
        this.refresh();
    }

    renderChart() {
        if (!this.canvasRef.el) {
            return;
        }
        const points = this.state.data ? this.state.data.points : [];
        const amount = this.state.data ? this.state.data.amount : 0;
        const data = {
            labels: points.map((p) => p.date),
            datasets: [
                { label: "Spent", data: points.map((p) => p.spent), borderColor: "#d9534f" },
                { label: "Budget", data: points.map(() => amount), borderColor: "#5cb85c" },
            ],
        };
        if (this.chart) {
            // update in place instead of creating a new chart on every change
            this.chart.data = data;
            this.chart.update();
        } else {
            this.chart = new Chart(this.canvasRef.el, {
                type: "line",
                data,
                options: { maintainAspectRatio: false, animation: false },
            });
        }
    }
}

registry.category("actions").add("hospital_budget.dashboard", BudgetDashboard);
