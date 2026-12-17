module traffic_light (
    input  wire clk,
    input  wire rst,
    input  wire tick,
    output wire red,
    output wire amber,
    output wire green
);
    localparam [1:0] RED = 2'd0, RED_AMBER = 2'd1, GREEN = 2'd2, AMBER = 2'd3;

    reg [1:0] state;

    always @(posedge clk) begin
        if (rst)
            state <= RED;
        else if (tick) begin
            case (state)
                RED:       state <= RED_AMBER;
                RED_AMBER: state <= GREEN;
                GREEN:     state <= AMBER;
                default:   state <= RED;
            endcase
        end
    end

    assign red   = (state == RED) || (state == RED_AMBER);
    assign amber = (state == RED_AMBER) || (state == AMBER);
    assign green = (state == GREEN);
endmodule
