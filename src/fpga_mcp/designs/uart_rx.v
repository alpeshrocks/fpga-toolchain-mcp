// 8N1 UART receiver. Synchronises the line, confirms the start bit at its
// midpoint, then samples each data bit at the middle of its period.
`default_nettype none

module uart_rx #(
    parameter CLKS_PER_BIT = 16
) (
    input  wire       clk,
    input  wire       rst,
    input  wire       rx,
    output reg  [7:0] data,
    output reg        valid,
    output reg        frame_error
);
    localparam IDLE = 2'd0, START = 2'd1, DATA = 2'd2, STOP = 2'd3;
    localparam DIV_WIDTH = $clog2(CLKS_PER_BIT);
    // Explicit truncation keeps the divider compares width-exact.
    localparam [31:0]          LAST_FULL = CLKS_PER_BIT - 1;
    localparam [31:0]          HALF_FULL = (CLKS_PER_BIT / 2) - 1;
    localparam [DIV_WIDTH-1:0] LAST      = LAST_FULL[DIV_WIDTH-1:0];
    localparam [DIV_WIDTH-1:0] HALF      = HALF_FULL[DIV_WIDTH-1:0];

    reg [1:0]           state;
    reg [DIV_WIDTH-1:0] div;
    reg [2:0]           bit_index;
    reg [7:0]           shift;
    reg                 rx_meta;
    reg                 rx_sync;

    always @(posedge clk) begin
        rx_meta <= rx;
        rx_sync <= rx_meta;
    end

    always @(posedge clk) begin
        if (rst) begin
            state       <= IDLE;
            div         <= {DIV_WIDTH{1'b0}};
            bit_index   <= 3'd0;
            shift       <= 8'd0;
            data        <= 8'd0;
            valid       <= 1'b0;
            frame_error <= 1'b0;
        end else begin
            valid <= 1'b0;
            case (state)
                IDLE: begin
                    div <= {DIV_WIDTH{1'b0}};
                    if (!rx_sync) state <= START;
                end
                START: begin
                    if (div == HALF) begin
                        div <= {DIV_WIDTH{1'b0}};
                        if (!rx_sync) begin
                            bit_index <= 3'd0;
                            state     <= DATA;
                        end else begin
                            state <= IDLE;
                        end
                    end else begin
                        div <= div + 1'b1;
                    end
                end
                DATA: begin
                    if (div == LAST) begin
                        div              <= {DIV_WIDTH{1'b0}};
                        shift[bit_index] <= rx_sync;
                        if (bit_index == 3'd7) state <= STOP;
                        else bit_index <= bit_index + 1'b1;
                    end else begin
                        div <= div + 1'b1;
                    end
                end
                default: begin
                    if (div == LAST) begin
                        div         <= {DIV_WIDTH{1'b0}};
                        data        <= shift;
                        valid       <= rx_sync;
                        frame_error <= !rx_sync;
                        state       <= IDLE;
                    end else begin
                        div <= div + 1'b1;
                    end
                end
            endcase
        end
    end
endmodule

`default_nettype wire
